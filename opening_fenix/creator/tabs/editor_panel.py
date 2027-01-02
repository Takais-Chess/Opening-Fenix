import json
from typing import Optional
from PyQt6 import sip
import chess
import chess.engine
import chess.pgn
import re
import collections

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QLabel, QPushButton, QMessageBox, QComboBox, QInputDialog, QDialog, QTextEdit, QHeaderView, QMenu, QTableWidgetItem, QToolTip
)
from PyQt6.QtCore import Qt, QTimer, QPoint, QThread
from PyQt6.QtGui import QAction, QColor, QBrush, QFontMetrics, QFont

from opening_fenix.core.models import Position, Metadata
from opening_fenix.core.db.database import DatabaseCorruptedException
from opening_fenix.core.utils import localize_san, get_elo_display, get_elo_internal, get_multilingual_comment_dict, clean_chessbase_annotations, has_meaningful_comment, resolve_engine_hash

from opening_fenix.gui.dialogs.repo_settings_dialog import RepoSettingsDialog
from opening_fenix.core.logger import logger

# Import centralized styles
from opening_fenix.gui.styles import COLORS, bring_window_to_front
from opening_fenix.gui.scaling import scale
from opening_fenix.core.translation import tr_ui


from opening_fenix.creator.widgets import (
    SortableTreeWidgetItem, BackParentsMenu, CommentTranslationThread,
)


def _cw_mod():
    import opening_fenix.creator.creator_window as _cw
    return _cw


class EditorPanelMixin:

    def open_task_center(self, initial_tab=None):
        from opening_fenix.gui.dialogs.task_center_dialog import TaskCenterDialog
        from PyQt6 import sip
        active_repo = getattr(self, 'active_repo_name', None) or (self.backend.active_repo_name if getattr(self, 'backend', None) else None)
        if not hasattr(self, 'task_center_dialog') or not self.task_center_dialog or sip.isdeleted(self.task_center_dialog):
            self.task_center_dialog = TaskCenterDialog(None, active_repo_name=active_repo)
        else:
            if active_repo and hasattr(self.task_center_dialog, 'set_active_repertoire'):
                self.task_center_dialog.set_active_repertoire(active_repo)
        if initial_tab is not None and not isinstance(initial_tab, bool) and hasattr(self.task_center_dialog, 'tabs'):
            self.task_center_dialog.tabs.setCurrentIndex(int(initial_tab))
        bring_window_to_front(self.task_center_dialog)

    def _on_background_task_finished(self, job, success, message):
        if success and getattr(self, 'active_repo_name', None) == job.repo_name:
            if hasattr(self, 'update_ui_from_fen'):
                self.update_ui_from_fen()
            if hasattr(self, 'update_structure_tree'):
                self.update_structure_tree()
            if hasattr(self, 'refresh_creator_info'):
                self.refresh_creator_info()
            if hasattr(self, 'update_hole_variation_combo'):
                self.update_hole_variation_combo()
            if hasattr(self, 'update_hole_data_warning'):
                self.update_hole_data_warning()

    def on_toggle_explanatory_comment(self, checked: bool):
        if not self._is_ui_valid() or not getattr(self, "backend", None):
            return
        fen = self.board_widget.board.fen()
        ok = self.backend.set_position_explanatory_comment(fen, bool(checked))
        if not ok and hasattr(self, "btn_explanatory_comment") and self.btn_explanatory_comment is not None:
            self.btn_explanatory_comment.blockSignals(True)
            self.btn_explanatory_comment.setChecked(False)
            self.btn_explanatory_comment.blockSignals(False)

    def _on_splitter_moved(self, pos=None, index=None):
        self._auto_size_board = False
        ctrl = getattr(self, '_board_corner_controller', None)
        if ctrl is not None:
            ctrl.clear_custom_size(restore_auto=False)
        if hasattr(self, 'main_splitter') and self.main_splitter:
            self.main_splitter.setStretchFactor(0, 0)
            self.main_splitter.setStretchFactor(1, 1)

    def _on_tab_changed(self, index):
        if not self._is_ui_valid(): return
        widget = self.tabs.widget(index)
        
        if getattr(self, 'tab_add_dummy', None) and widget == self.tab_add_dummy:
            # We clicked the + tab! Revert silently to the previous index and open quick menu
            self.tabs.blockSignals(True)
            if hasattr(self, '_last_tab_index') and self._last_tab_index < self.tabs.count() - 1:
                self.tabs.setCurrentIndex(self._last_tab_index)
            else:
                self.tabs.setCurrentIndex(0)
            self.tabs.blockSignals(False)
            QTimer.singleShot(0, self.show_add_tab_menu)
            return
            
        self._last_tab_index = index
        
        if widget == self.tab_transpositions:
            self.update_transpositions_tab()
        else:
            if getattr(self, "_transposition_highlight_move", None):
                self._transposition_highlight_fen = None
                self._transposition_highlight_move = None
                if hasattr(self, "board_widget") and self.board_widget:
                    s_move = getattr(self, "_search_highlight_move", None)
                    if s_move:
                        self.board_widget.last_move = s_move
                    elif len(self.board_widget.board.move_stack) > 0:
                        self.board_widget.last_move = self.board_widget.board.peek()
                    else:
                        self.board_widget.last_move = None
                    self.board_widget.update()
        if widget == self.tab_analysis:
            self.resize_common_moves_columns()
            self.adjust_engine_columns()
            QTimer.singleShot(0, self.resize_common_moves_columns)
            QTimer.singleShot(0, self.adjust_engine_columns)
        if widget == self.tab_holes:
            self._holes_tab_dirty = False
            self.update_hole_level_combo()
            self.update_hole_variation_combo()
            self.on_hole_mode_change()
            self.update_hole_data_warning()
            if hasattr(self, "_refresh_hole_hub_level_availability"):
                self._refresh_hole_hub_level_availability()
            if hasattr(self, "_refresh_hole_exemption_ui"):
                self._refresh_hole_exemption_ui()
        if widget == self.tab_kontrolle:
            force_kontrolle = getattr(self, "_kontrolle_tab_dirty", False)
            self._kontrolle_tab_dirty = False
            levels = self.backend.get_repertoire_levels() if self.backend else []
            current_combo_levels = [
                (self.combo_overhaul_level.itemData(i), self.combo_overhaul_level.itemText(i))
                for i in range(1, self.combo_overhaul_level.count())
            ] if hasattr(self, "combo_overhaul_level") else []
            db_levels = [(lvl.get("order"), f"Level {lvl.get('order')} ({lvl.get('name')})") for lvl in levels]
            if force_kontrolle or current_combo_levels != db_levels:
                self.init_management_slots(preserve_current=not force_kontrolle)
            self.update_overhaul_progress()

        QTimer.singleShot(0, self.trigger_board_adjust)

    def open_tab_settings(self):
        from PyQt6 import sip
        from opening_fenix.gui.dialogs.repo_settings_dialog import RepoSettingsDialog
        active_repo = getattr(self, 'active_repo_name', None) or getattr(self.backend, 'active_repo_name', None)
        if active_repo and getattr(self.backend, 'active_repo_name', None) != active_repo:
            try:
                self.backend.load_repertoire(active_repo, self.is_test)
            except DatabaseCorruptedException as e:
                logger.error(f"CreatorWindow: Failed to load corrupted repertoire '{active_repo}': {e}")
                QMessageBox.critical(
                    self,
                    tr_ui("main.dlg_db_defective_title", "Database corrupted"),
                    tr_ui(
                        "creator.msg_repo_corrupted_load",
                        "The repertoire '{name}' is corrupted and cannot be loaded.\n\nError: {error}",
                        name=active_repo,
                        error=e,
                    ),
                )
                return

        if not hasattr(self, 'repo_settings_dialog') or not self.repo_settings_dialog or sip.isdeleted(self.repo_settings_dialog):
            self.repo_settings_dialog = RepoSettingsDialog(self, self.backend)
            self.repo_settings_dialog.finished.connect(self._on_settings_closed)
        else:
            self.repo_settings_dialog.backend = self.backend
            if hasattr(self.repo_settings_dialog, 'on_reopen'):
                self.repo_settings_dialog.on_reopen()

        if hasattr(self.repo_settings_dialog, 'select_course') and active_repo:
            self.repo_settings_dialog.select_course(active_repo)

        if hasattr(self.repo_settings_dialog, "navigate_to_creator_workspace"):
            self.repo_settings_dialog.navigate_to_creator_workspace()
        else:
            self.repo_settings_dialog.sidebar.setCurrentRow(1) # Design & Audio page containing tab settings
        bring_window_to_front(self.repo_settings_dialog)

    def _toggle_creator_tab(self, key: str, visible: bool):
        active_tabs = list(self.config.get("creator_active_tabs", ["DETAILS", "ANALYSIS"]))
        if visible:
            if key not in active_tabs:
                active_tabs.append(key)
        else:
            if key in active_tabs and len(active_tabs) > 1:
                active_tabs.remove(key)
            else:
                return
        self.set_setting("creator_active_tabs", active_tabs)
        self.apply_tab_visibility()
        if visible and key in self._all_tabs:
            widget, _ = self._all_tabs[key]
            idx = self.tabs.indexOf(widget)
            if idx >= 0:
                self.tabs.setCurrentIndex(idx)
        if hasattr(self, 'repo_settings_dialog') and self.repo_settings_dialog and hasattr(self.repo_settings_dialog, 'sync_creator_tab_checkboxes'):
            self.repo_settings_dialog.sync_creator_tab_checkboxes()

    def _build_add_tab_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.setStyleSheet(self.styleSheet())
        active_tabs = list(self.config.get("creator_active_tabs", ["DETAILS", "ANALYSIS"]))
        order = ["DETAILS", "ANALYSIS", "TRANSPOSITIONS", "HOLES", "KONTROLLE"]
        for key in order:
            if key not in self._all_tabs:
                continue
            _, title = self._all_tabs[key]
            act = menu.addAction(title.replace("&", "&&"))
            act.setCheckable(True)
            is_checked = key in active_tabs
            act.setChecked(is_checked)
            act.setData(key)
            if len(active_tabs) <= 1 and is_checked:
                act.setEnabled(False)
            act.triggered.connect(lambda checked, k=key: self._toggle_creator_tab(k, checked))

        menu.addSeparator()
        act_settings = menu.addAction(
            tr_ui("creator.menu_tab_settings", "⚙️ Arbeitsbereich-Einstellungen öffnen…")
        )
        act_settings.setData("__OPEN_TAB_SETTINGS__")
        act_settings.triggered.connect(self.open_tab_settings)
        return menu

    def show_add_tab_menu(self, anchor_pos=None):
        if not self._is_ui_valid() or self.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen):
            return
        menu = self._build_add_tab_menu()
        if anchor_pos is None:
            add_idx = self.tabs.indexOf(self.tab_add_dummy) if hasattr(self, "tab_add_dummy") else -1
            if add_idx >= 0:
                rect = self.tabs.tabBar().tabRect(add_idx)
                anchor_pos = self.tabs.tabBar().mapToGlobal(rect.bottomLeft())
            else:
                anchor_pos = self.tabs.mapToGlobal(QPoint(0, 0))
        menu.exec(anchor_pos)

    def show_tab_context_menu(self, pos):
        index = self.tabs.tabBar().tabAt(pos)
        if index < 0:
            return
        if self.tabs.widget(index) == getattr(self, 'tab_add_dummy', None):
            self.show_add_tab_menu(anchor_pos=self.tabs.tabBar().mapToGlobal(pos))
            return
        active_tabs = self.config.get("creator_active_tabs", ["DETAILS", "ANALYSIS"])
        menu = QMenu(self)
        hide_action = menu.addAction(
            tr_ui("creator.menu_hide_tab", "Tab '{tab}' ausblenden", tab=self.tabs.tabText(index))
        )
        if len(active_tabs) <= 1:
            hide_action.setEnabled(False)
        action = menu.exec(self.tabs.tabBar().mapToGlobal(pos))
        if action == hide_action:
            self.hide_tab_by_index(index)

    def hide_tab_by_index(self, index):
        tab_title = self.tabs.tabText(index)
        target_key = None
        for key, (widget, title) in self._all_tabs.items():
            if title == tab_title:
                target_key = key
                break
        
        if target_key:
            active_tabs = list(self.config.get("creator_active_tabs", ["DETAILS", "ANALYSIS"]))
            if target_key in active_tabs and len(active_tabs) > 1:
                active_tabs.remove(target_key)
                self.set_setting("creator_active_tabs", active_tabs)
                self.apply_tab_visibility()
                if hasattr(self, 'repo_settings_dialog') and self.repo_settings_dialog and hasattr(self.repo_settings_dialog, 'sync_creator_tab_checkboxes'):
                    self.repo_settings_dialog.sync_creator_tab_checkboxes()

    def apply_tab_visibility(self):
        # Determine which tabs should be visible
        active_tabs = self.config.get("creator_active_tabs", ["DETAILS", "ANALYSIS"])
        
        # Remember current index if possible
        current_text = ""
        if self.tabs.count() > 0:
            current_text = self.tabs.tabText(self.tabs.currentIndex())

        # Block signals to prevent triggering currentChanged (and thus open_tab_settings)
        self.tabs.blockSignals(True)

        # Clear current tabs without deleting the widgets
        while self.tabs.count() > 0:
            self.tabs.removeTab(0)
            
        # Re-add requested tabs in specific order
        order = ["DETAILS", "ANALYSIS", "TRANSPOSITIONS", "HOLES", "KONTROLLE"]
        for key in order:
            if key in active_tabs and key in self._all_tabs:
                widget, title = self._all_tabs[key]
                self.tabs.addTab(widget, title)
                
        # Add the + dummy tab at the end
        if not hasattr(self, 'tab_add_dummy'):
            self.tab_add_dummy = QWidget()
        add_idx = self.tabs.addTab(self.tab_add_dummy, " + ")
        self.tabs.setTabToolTip(
            add_idx,
            tr_ui("creator.tab_add_tooltip", "Tabs ein- oder ausblenden"),
        )
                
        # Restore index if possible (never leave the dummy + tab selected)
        if current_text:
            for i in range(self.tabs.count()):
                if self.tabs.tabText(i) == current_text and self.tabs.widget(i) != self.tab_add_dummy:
                    self.tabs.setCurrentIndex(i)
                    break

        cur_idx = self.tabs.currentIndex()
        if cur_idx >= 0 and self.tabs.widget(cur_idx) != self.tab_add_dummy:
            self._last_tab_index = cur_idx
        else:
            self._last_tab_index = 0

        self.tabs.blockSignals(False)

    def show_comment_lang_menu(self):
        menu = QMenu(self)
        
        # Dual Translation Mode Submenu
        menu_split = menu.addMenu(tr_ui("creator.menu_translation_split", "🪟 Übersetzungs-Ansicht (Split-View)"))
        
        if getattr(self, "dual_comment_mode", False):
            act_off = menu_split.addAction(tr_ui("creator.split_disable", "✓ Split-View schließen (Einzelsprache)"))
            act_off.triggered.connect(self.disable_dual_comment_mode)
            menu_split.addSeparator()

        act_en_de = menu_split.addAction(tr_ui("creator.dual_lang_en_to_de", "🇬🇧 EN (Source) ➜ 🇩🇪 DE (Target)"))
        act_en_de.triggered.connect(lambda: self.enable_dual_comment_mode("en", "de"))

        act_de_en = menu_split.addAction(tr_ui("creator.dual_lang_de_to_en", "🇩🇪 DE (Source) ➜ 🇬🇧 EN (Target)"))
        act_de_en.triggered.connect(lambda: self.enable_dual_comment_mode("de", "en"))

        menu_split.addSeparator()
        act_custom = menu_split.addAction(tr_ui("creator.split_custom", "+ Anderes Sprachpaar..."))
        act_custom.triggered.connect(self.choose_custom_dual_pair)

        menu.addSeparator()

        # Option to show all languages
        is_all = (self.active_comment_lang == "all" and not getattr(self, "dual_comment_mode", False))
        prefix_all = "✓ " if is_all else "   "
        act_all = menu.addAction(f"{prefix_all}🌐 {tr_ui('creator.lang_all', 'Alle Sprachen ([:de]... [:en]...)')}")
        act_all.triggered.connect(lambda: self.switch_comment_lang("all"))
        
        menu.addSeparator()
        
        # Standard languages
        langs = [("de", "🇩🇪 Deutsch (DE)"), ("en", "🇬🇧 English (EN)")]
        
        # Add any extra custom languages currently in this position's comment dictionary
        known_codes = {code for code, label in langs}
        for code in self.current_position_comments.keys():
            if code and code not in known_codes and len(code) <= 5:
                langs.append((code, f"🌐 {code.upper()}"))
                
        for code, label in langs:
            c_val = self.current_position_comments.get(code, "")
            has_comment = has_meaningful_comment(c_val)
            badge = " 📝" if has_comment else ""
            is_active = (code == self.active_comment_lang and not getattr(self, "dual_comment_mode", False))
            prefix = "✓ " if is_active else "   "
            
            action = menu.addAction(f"{prefix}{label}{badge}")
            action.triggered.connect(lambda _, c=code: self.switch_comment_lang(c))
            
        menu.addSeparator()
        add_action = menu.addAction(tr_ui("creator.add_comment_lang", "+ Andere Sprache..."))
        add_action.triggered.connect(self.add_custom_comment_lang)
        
        if hasattr(self, 'btn_lang_comment'):
            menu.exec(self.btn_lang_comment.mapToGlobal(QPoint(0, self.btn_lang_comment.height())))

    def _update_variation_suggestions(self, fen: Optional[str] = None):
        """Updates the 💡 suggestion button for the first empty variation slot if this position starts a recognized opening."""
        if not self._is_ui_valid(): return
        if not hasattr(self, 'btn_suggest_v1') or self.btn_suggest_v1 is None or sip.isdeleted(self.btn_suggest_v1): return

        # Hide all suggestion buttons by default so they only appear when an empty slot can be suggested
        for idx in (1, 2, 3):
            btn = getattr(self, f"btn_suggest_v{idx}", None)
            if btn and not sip.isdeleted(btn):
                btn.setVisible(False)

        if not fen and hasattr(self, 'board_widget') and hasattr(self.board_widget, 'board'):
            fen = self.board_widget.board.fen()
        if not fen:
            self._cached_suggested_name = None
            return

        edit_lang = self.dual_target_lang if getattr(self, "dual_comment_mode", False) else (self.active_comment_lang if self.active_comment_lang != "all" else "de")

        from opening_fenix.core.services.opening_name_service import get_suggested_variation_names
        sug = get_suggested_variation_names(fen, lang=edit_lang)
        if not sug:
            self._cached_suggested_name = None
            return

        def is_filled_slot(idx):
            line_edit = getattr(self, f"i_v{idx}", None)
            if not line_edit or sip.isdeleted(line_edit):
                return False
            has_text = bool(line_edit.text().strip())
            placeholder = line_edit.placeholderText()
            default_placeholder = tr_ui(f"creator.variant_placeholder_{idx}", f"Variante {idx}")
            is_default = (not placeholder) or placeholder.strip() == default_placeholder or placeholder.startswith(default_placeholder + " (")
            has_inherited = bool(placeholder and placeholder.strip() and not is_default)
            return has_text or has_inherited

        def get_slot_text(idx):
            line_edit = getattr(self, f"i_v{idx}", None)
            txt = line_edit.text().strip() if (line_edit and not sip.isdeleted(line_edit)) else ""
            if txt:
                return txt
            inh_dict = getattr(self, 'current_position_inherited_variations', {}).get(idx, {})
            return inh_dict.get(edit_lang, "").strip()

        # Find the target slot (first empty slot in this line)
        target_slot = None
        for idx in (1, 2, 3):
            if not is_filled_slot(idx):
                target_slot = idx
                break

        if target_slot is None:
            # All variation slots are already filled in this line
            self._cached_suggested_name = None
            return

        # Collect existing variation names in this line
        existing_names = [get_slot_text(idx).lower() for idx in (1, 2, 3) if get_slot_text(idx)]

        v1_sug = sug.get("v1")
        v2_sug = sug.get("v2")
        v3_sug = sug.get("v3")
        full_sug = sug.get("full_name_localized") or sug.get("full_name") or v1_sug

        # Candidate name appropriate for target slot
        candidate_name = None
        if target_slot == 1:
            candidate_name = full_sug if v2_sug else v1_sug
        elif target_slot == 2:
            candidate_name = v2_sug
        elif target_slot == 3:
            candidate_name = v3_sug

        if not candidate_name:
            self._cached_suggested_name = None
            return

        # Check if the line already contains this variation name
        def name_already_in_line(cand: str, existing_list: list) -> bool:
            cand_lower = cand.lower().strip()
            stop_words = {'variante', 'variation', 'defense', 'verteidigung', 'opening', 'eröffnung', 'erffnung', 'system', 'attack', 'angriff', 'game', 'spiel', 'partie'}
            for ext in existing_list:
                ext_lower = ext.lower().strip()
                if not ext_lower: continue
                if cand_lower in ext_lower or ext_lower in cand_lower:
                    return True
                import re
                cand_words = [w for w in re.split(r'[\s\-:,]+', cand_lower) if len(w) >= 4 and w not in stop_words]
                ext_words = [w for w in re.split(r'[\s\-:,]+', ext_lower) if len(w) >= 4 and w not in stop_words]
                for cw in cand_words:
                    for ew in ext_words:
                        prefix_len = min(5, len(cw), len(ew))
                        if prefix_len >= 4 and (cw.startswith(ew[:prefix_len]) or ew.startswith(cw[:prefix_len])):
                            return True
            return False

        if name_already_in_line(candidate_name, existing_names):
            self._cached_suggested_name = None
            return

        self._cached_suggested_name = candidate_name
        self._cached_target_slot = target_slot

        target_btn = getattr(self, f"btn_suggest_v{target_slot}", None)
        if target_btn and not sip.isdeleted(target_btn):
            target_btn.setVisible(True)
            target_btn.setEnabled(True)
            target_btn.setToolTip(tr_ui("creator.tooltip_suggest_var", "💡 Vorschlag: '{name}' (Klicken zum Übernehmen)", name=candidate_name))

    def apply_suggested_variation_name(self, idx: int):
        """Applies the cached suggested variation name for slot idx into the line edit."""
        name = getattr(self, '_cached_suggested_name', None)
        if not name:
            return
        line_edit = getattr(self, f"i_v{idx}", None)
        if line_edit and not sip.isdeleted(line_edit):
            line_edit.setText(name)
            self.on_details_changed()
            self.save_current_details_now()

    def _update_variant_inputs_display(self):
        """Updates i_v1, i_v2, i_v3 text and placeholders based on active/dual comment language."""
        if not self._is_ui_valid(): return
        if not hasattr(self, 'i_v1') or self.i_v1 is None or sip.isdeleted(self.i_v1): return
        edit_lang = self.dual_target_lang if getattr(self, "dual_comment_mode", False) else (self.active_comment_lang if self.active_comment_lang != "all" else "de")
        
        self.block_signals_details(True)
        v_inputs = {1: self.i_v1, 2: self.i_v2, 3: self.i_v3}
        for idx, inp in v_inputs.items():
            if inp is None or sip.isdeleted(inp):
                continue
            v_dict = getattr(self, 'current_position_variations', {}).get(idx, {})
            inh_dict = getattr(self, 'current_position_inherited_variations', {}).get(idx, {})
            is_inh = getattr(self, 'current_position_v_inherited', {}).get(idx, False)
            
            lang_tag = f" ({edit_lang.upper()})"
            if not is_inh:
                inp.setText(v_dict.get(edit_lang, ""))
            else:
                inp.setText("")
            
            inh_val = inh_dict.get(edit_lang, "")
            if is_inh and inh_val:
                inp.setPlaceholderText(f"{inh_val}{lang_tag}")
            else:
                inp.setPlaceholderText(f"{tr_ui(f'creator.variant_placeholder_{idx}', f'Variante {idx}')}{lang_tag}")
        self.block_signals_details(False)
        self._update_variant_visibility()
        self._update_variation_suggestions()

    def switch_comment_lang(self, lang_code):
        if hasattr(self, 'txt_c') and getattr(self, 'details_changed', False):
            self.save_current_details_now()

        if getattr(self, "dual_comment_mode", False):
            self.dual_comment_mode = False
            if hasattr(self, 'dual_bridge_bar'):
                self.dual_bridge_bar.setVisible(False)
            if hasattr(self, 'txt_c_dual'):
                self.txt_c_dual.setVisible(False)
            if hasattr(self, 'txt_c'):
                self.txt_c.setMinimumHeight(scale(150))
                self.txt_c.setMaximumHeight(16777215)
                self.txt_c.setPlaceholderText(tr_ui("creator.comment_placeholder", "Stellungs-Kommentar hier eingeben..."))
            if hasattr(self, 'comment_container') and self.comment_container.layout():
                layout = self.comment_container.layout()
                layout.setStretch(0, 1)
                layout.setStretch(1, 0)
                layout.setStretch(2, 0)
            
        self.active_comment_lang = lang_code.lower()
        if (
            getattr(self, "backend", None)
            and getattr(self.backend, "active_repo_name", None)
            and hasattr(self.backend, "set_meta")
        ):
            self.backend.set_meta("creator_last_comment_lang", self.active_comment_lang)
        
        self.block_signals_details(True)
        from opening_fenix.core.utils import clean_chessbase_annotations
        if self.active_comment_lang == "all":
            if self.current_position_comments:
                formatted_all = "\n".join([f"[:{k}] {clean_chessbase_annotations(v)}" for k, v in self.current_position_comments.items()])
                self.txt_c.setPlainText(formatted_all.strip())
            else:
                self.txt_c.setPlainText("")
        else:
            c_text = self.current_position_comments.get(self.active_comment_lang, "")
            eval_sym = self.get_current_position_eval_symbol(use_ui=False)
            if eval_sym and not c_text:
                c_text = eval_sym
                self.current_position_comments[self.active_comment_lang] = eval_sym
            self.txt_c.setPlainText(clean_chessbase_annotations(c_text))
        self.block_signals_details(False)
        
        self.update_symbol_buttons_style(self.get_current_position_eval_symbol())
        self.update_comment_lang_button_style()
        self._update_variant_inputs_display()
        self.refresh_candidate_moves_table()
        self._refresh_spell_checkers()

    def _refresh_spell_checkers(self):
        """Refreshes spell check highlighting when language or state changes."""
        try:
            if hasattr(self, 'txt_c') and hasattr(self.txt_c, '_spell_highlighter'):
                self.txt_c._spell_highlighter.rehighlight()
            if hasattr(self, 'txt_c_dual') and hasattr(self.txt_c_dual, '_spell_highlighter'):
                self.txt_c_dual._spell_highlighter.rehighlight()
        except Exception:
            pass

    def enable_dual_comment_mode(self, source_lang="en", target_lang="de"):
        if hasattr(self, 'txt_c') and getattr(self, 'details_changed', False):
            self.save_current_details_now()
            
        self.dual_comment_mode = True
        self.dual_source_lang = source_lang.lower().strip()
        self.dual_target_lang = target_lang.lower().strip()
        self.active_comment_lang = self.dual_target_lang

        if hasattr(self, 'lbl_dual_pair'):
            self.lbl_dual_pair.setText(f"{self.dual_source_lang.upper()} ➜ {self.dual_target_lang.upper()}")

        if hasattr(self, 'dual_bridge_bar'):
            self.dual_bridge_bar.setVisible(True)
        if hasattr(self, 'txt_c_dual'):
            self.txt_c_dual.setVisible(True)
            self.txt_c_dual.setMinimumHeight(scale(60))
            self.txt_c_dual.setMaximumHeight(16777215)
            self.txt_c_dual.setPlaceholderText(f"{self.dual_target_lang.upper()} ({tr_ui('creator.target_label', 'Übersetzung')})...")
        if hasattr(self, 'txt_c'):
            self.txt_c.setMinimumHeight(scale(60))
            self.txt_c.setMaximumHeight(16777215)
            self.txt_c.setPlaceholderText(f"{self.dual_source_lang.upper()} ({tr_ui('creator.source_label', 'Original')})...")
        if hasattr(self, 'comment_container') and self.comment_container.layout():
            layout = self.comment_container.layout()
            layout.setStretch(0, 1)
            layout.setStretch(1, 0)
            layout.setStretch(2, 1)

        self.block_signals_details(True)
        from opening_fenix.core.utils import clean_chessbase_annotations
        src_text = self.current_position_comments.get(self.dual_source_lang, "")
        tgt_text = self.current_position_comments.get(self.dual_target_lang, "")

        eval_sym = self.get_current_position_eval_symbol(use_ui=False)
        if eval_sym and not tgt_text and src_text:
            tgt_text = eval_sym
            self.current_position_comments[self.dual_target_lang] = eval_sym

        self.txt_c.setPlainText(clean_chessbase_annotations(src_text))
        if hasattr(self, 'txt_c_dual'):
            self.txt_c_dual.setPlainText(clean_chessbase_annotations(tgt_text))
        self.block_signals_details(False)

        self.update_symbol_buttons_style(eval_sym)
        self.update_comment_lang_button_style()
        self._update_variant_inputs_display()
        self.refresh_candidate_moves_table()
        self._refresh_spell_checkers()

    def disable_dual_comment_mode(self):
        if hasattr(self, 'txt_c') and getattr(self, 'details_changed', False):
            self.save_current_details_now()

        self.dual_comment_mode = False
        if hasattr(self, 'dual_bridge_bar'):
            self.dual_bridge_bar.setVisible(False)
        if hasattr(self, 'txt_c_dual'):
            self.txt_c_dual.setVisible(False)
        if hasattr(self, 'txt_c'):
            self.txt_c.setMinimumHeight(scale(150))
            self.txt_c.setMaximumHeight(16777215)
            self.txt_c.setPlaceholderText(tr_ui("creator.comment_placeholder", "Stellungs-Kommentar hier eingeben..."))
        if hasattr(self, 'comment_container') and self.comment_container.layout():
            layout = self.comment_container.layout()
            layout.setStretch(0, 1)
            layout.setStretch(1, 0)
            layout.setStretch(2, 0)

        self.switch_comment_lang(self.active_comment_lang)

    def choose_custom_dual_pair(self):
        src, ok1 = QInputDialog.getText(
            self,
            tr_ui("creator.dlg_split_src_title", "Quellsprache"),
            tr_ui("creator.dlg_split_src_prompt", "Quell-Sprachcode (z. B. en, de, es):"),
            text=self.dual_source_lang
        )
        if not ok1 or not src.strip(): return
        tgt, ok2 = QInputDialog.getText(
            self,
            tr_ui("creator.dlg_split_tgt_title", "Zielsprache"),
            tr_ui("creator.dlg_split_tgt_prompt", "Ziel-Sprachcode (z. B. de, en, fr):"),
            text=self.dual_target_lang
        )
        if not ok2 or not tgt.strip(): return
        self.enable_dual_comment_mode(src.strip().lower()[:5], tgt.strip().lower()[:5])

    def swap_dual_comment_languages(self):
        """Swaps source and target languages and their comment texts in dual translation mode."""
        if not getattr(self, "dual_comment_mode", False):
            return

        tag_str = self.board_widget.get_chessbase_annotation_tags() if hasattr(self, 'board_widget') else ""
        from opening_fenix.core.utils import clean_chessbase_annotations

        def attach_tags(val: str) -> str:
            clean = clean_chessbase_annotations(val)
            if tag_str and clean:
                return f"{tag_str} {clean}".strip()
            elif tag_str:
                return tag_str
            return clean

        src_text = self.txt_c.toPlainText().strip() if hasattr(self, 'txt_c') else ""
        tgt_text = self.txt_c_dual.toPlainText().strip() if hasattr(self, 'txt_c_dual') else ""

        if src_text or tag_str:
            self.current_position_comments[self.dual_source_lang] = attach_tags(src_text)
        elif self.dual_source_lang in self.current_position_comments:
            del self.current_position_comments[self.dual_source_lang]

        if tgt_text or tag_str:
            self.current_position_comments[self.dual_target_lang] = attach_tags(tgt_text)
        elif self.dual_target_lang in self.current_position_comments:
            del self.current_position_comments[self.dual_target_lang]

        old_src = self.dual_source_lang
        old_tgt = self.dual_target_lang
        self.dual_source_lang = old_tgt
        self.dual_target_lang = old_src
        self.active_comment_lang = self.dual_target_lang

        if hasattr(self, 'lbl_dual_pair'):
            self.lbl_dual_pair.setText(f"{self.dual_source_lang.upper()} ➜ {self.dual_target_lang.upper()}")
        if hasattr(self, 'txt_c'):
            self.txt_c.setPlaceholderText(f"{self.dual_source_lang.upper()} ({tr_ui('creator.source_label', 'Original')})...")
        if hasattr(self, 'txt_c_dual'):
            self.txt_c_dual.setPlaceholderText(f"{self.dual_target_lang.upper()} ({tr_ui('creator.target_label', 'Übersetzung')})...")

        self.block_signals_details(True)
        new_src = self.current_position_comments.get(self.dual_source_lang, "")
        new_tgt = self.current_position_comments.get(self.dual_target_lang, "")
        self.txt_c.setPlainText(clean_chessbase_annotations(new_src))
        if hasattr(self, 'txt_c_dual'):
            self.txt_c_dual.setPlainText(clean_chessbase_annotations(new_tgt))
        self.block_signals_details(False)

        self.update_comment_lang_button_style()
        self._update_variant_inputs_display()
        self.details_changed = True
        self.save_timer.start()
        self._refresh_spell_checkers()

    def copy_source_comment_to_dual(self):
        if not hasattr(self, 'txt_c_dual') or not hasattr(self, 'txt_c'):
            return
        src_text = self.txt_c.toPlainText()
        if not src_text.strip():
            return
        curr_target = self.txt_c_dual.toPlainText().strip()
        if curr_target:
            from PyQt6.QtWidgets import QMessageBox
            reply = QMessageBox.question(
                self,
                tr_ui("creator.copy_confirm_title", "Übersetzung überschreiben?"),
                tr_ui("creator.copy_confirm_msg", "Möchtest du das aktuelle Übersetzungsfeld mit dem Quelltext überschreiben?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        self.txt_c_dual.setPlainText(src_text)
        self.on_details_changed()

    def auto_translate_comment(self):
        """Translates Box 1 source comment to Box 2 target language asynchronously via Google Translate."""
        if not hasattr(self, 'txt_c') or not hasattr(self, 'txt_c_dual'):
            return
        src_text = self.txt_c.toPlainText().strip()
        if not src_text:
            return

        curr_target = self.txt_c_dual.toPlainText().strip()
        if curr_target:
            from PyQt6.QtWidgets import QMessageBox
            reply = QMessageBox.question(
                self,
                tr_ui("creator.translate_confirm_title", "Übersetzung überschreiben?"),
                tr_ui("creator.translate_confirm_msg", "Möchtest du das aktuelle Übersetzungsfeld durch eine automatische Übersetzung überschreiben?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        self._orig_translate_btn_text = self.btn_auto_translate.text()
        self.btn_auto_translate.setText(tr_ui("creator.translating_status", "⏳ Übersetzen..."))
        self.btn_auto_translate.setEnabled(False)

        self.translation_thread = CommentTranslationThread(
            src_text,
            src_lang=self.dual_source_lang,
            tgt_lang=self.dual_target_lang,
            parent=self
        )
        self.translation_thread.finished_signal.connect(self._on_comment_translation_finished)
        self.translation_thread.start()

    def _on_comment_translation_finished(self, translated_text: str, success: bool):
        from opening_fenix.core.utils import clean_chessbase_annotations
        if hasattr(self, 'btn_auto_translate') and self.btn_auto_translate:
            self.btn_auto_translate.setText(getattr(self, '_orig_translate_btn_text', tr_ui("creator.btn_translate", "⚡ Übersetzen")))
            self.btn_auto_translate.setEnabled(True)

        if not success:
            from PyQt6.QtWidgets import QMessageBox
            QMessageBox.warning(
                self,
                tr_ui("creator.translate_error_title", "Übersetzungsfehler"),
                tr_ui("creator.translate_error_msg", "Die Übersetzung ist fehlgeschlagen. Bitte prüfe deine Internetverbindung.")
            )
            return

        if hasattr(self, 'txt_c_dual') and self.txt_c_dual:
            self.txt_c_dual.setPlainText(clean_chessbase_annotations(translated_text))
            self.on_details_changed()

    def on_board_drawings_changed(self):
        """Automatically saves arrows and square highlights drawn on the board to the position comment."""
        if getattr(self, '_loading_details', False):
            return
        if not self._is_ui_valid() or not self.backend or not self.backend.active_repo_name:
            return

        tag_str = self.board_widget.get_chessbase_annotation_tags()
        from opening_fenix.core.utils import clean_chessbase_annotations

        if not self.current_position_comments:
            if tag_str:
                self.current_position_comments = {self.active_comment_lang if self.active_comment_lang != "all" else "de": tag_str}
        else:
            for lang in list(self.current_position_comments.keys()):
                clean = clean_chessbase_annotations(self.current_position_comments[lang])
                if tag_str and clean:
                    self.current_position_comments[lang] = f"{tag_str} {clean}".strip()
                elif tag_str:
                    self.current_position_comments[lang] = tag_str
                else:
                    self.current_position_comments[lang] = clean

        self.details_changed = True
        self.save_timer.start()

    def add_custom_comment_lang(self):
        code, ok = QInputDialog.getText(
            self, 
            tr_ui("creator.dlg_add_lang_title", "Sprache hinzufügen"),
            tr_ui("creator.dlg_add_lang_prompt", "Gib den 2-stelligen Sprachcode ein (z. B. es, fr, ru):")
        )
        if ok and code.strip():
            c = code.strip().lower()[:5]
            self.switch_comment_lang(c)

    def update_comment_lang_button_style(self):
        if not hasattr(self, 'btn_lang_comment'): return

        if self.active_comment_lang == "all":
            state_key = ("all", False, ())
            if getattr(self, '_last_lang_btn_state', None) == state_key:
                return
            self._last_lang_btn_state = state_key
            all_btn_text = tr_ui("creator.lang_all_btn", "ALLE")
            self.btn_lang_comment.setText(f"🌐 {all_btn_text}")
            self.btn_lang_comment.setStyleSheet(f"""
                QPushButton {{
                    background-color: {COLORS['glass_bg']};
                    border: 1px solid {COLORS['glass_border']};
                    border-radius: {scale(4)}px;
                    font-weight: bold;
                    font-size: {scale(13)}px;
                    color: {COLORS['brown_text']};
                    padding: 0px {scale(6)}px;
                }}
                QPushButton:hover {{
                    background-color: rgba(255, 255, 255, 0.7);
                }}
            """)
            self.btn_lang_comment.setToolTip(tr_ui("creator.lang_all_tooltip", "Kommentar-Sprache: Alle Sprachen ([:de] ... [:en] ...)"))
            return

        code_str = self.active_comment_lang.upper()
        curr_text = self.current_position_comments.get(self.active_comment_lang, "").strip()
        other_langs = tuple(k.upper() for k, v in self.current_position_comments.items() if k != self.active_comment_lang and v and v.strip())
        highlight = bool(not curr_text and other_langs)
        state_key = (code_str, highlight, other_langs if highlight else ())
        if getattr(self, '_last_lang_btn_state', None) == state_key:
            return
        self._last_lang_btn_state = state_key

        self.btn_lang_comment.setText(f"🌐 {code_str}")

        if highlight:
            # Highlight state: BRIGHTER color when current lang is empty but comments exist in another lang!
            self.btn_lang_comment.setStyleSheet(f"""
                QPushButton {{
                    background-color: {COLORS['burnt_orange']};
                    color: white;
                    border: 2px solid #e67e22;
                    border-radius: {scale(4)}px;
                    font-weight: bold;
                    font-size: {scale(13)}px;
                    padding: 0px {scale(6)}px;
                }}
                QPushButton:hover {{
                    background-color: #e67e22;
                }}
            """)
            prefix_txt = tr_ui("creator.lang_tooltip_prefix", "Kommentar-Sprache:")
            empty_txt = tr_ui("creator.lang_empty", "Leer")
            other_txt = tr_ui("creator.lang_other_exists", "Kommentar in anderer Sprache ({langs}) vorhanden!", langs=", ".join(other_langs))
            self.btn_lang_comment.setToolTip(
                f"{prefix_txt} {code_str} ({empty_txt})\n"
                f"⚠️ {other_txt}"
            )
        else:
            # Normal lowkey style matching SymbolButton
            self.btn_lang_comment.setStyleSheet(f"""
                QPushButton {{
                    background-color: {COLORS['glass_bg']};
                    border: 1px solid {COLORS['glass_border']};
                    border-radius: {scale(4)}px;
                    font-weight: bold;
                    font-size: {scale(13)}px;
                    color: {COLORS['brown_text']};
                    padding: 0px {scale(6)}px;
                }}
                QPushButton:hover {{
                    background-color: rgba(255, 255, 255, 0.7);
                }}
            """)
            self.btn_lang_comment.setToolTip(tr_ui("creator.lang_select_tooltip", "Kommentar-Sprache wählen (Aktuell: {code_str})", code_str=code_str))


    def _update_variant_visibility(self):
        if not self._is_ui_valid(): return
        
        # A field is considered 'filled' if it has typed text 
        # OR if it has placeholder text that isn't the default "Variante X"
        def is_filled(line_edit, default_placeholder):
            has_text = bool(line_edit.text().strip())
            placeholder = line_edit.placeholderText()
            is_default = (not placeholder) or placeholder.strip() == default_placeholder or placeholder.startswith(default_placeholder + " (")
            has_inherited = bool(placeholder and placeholder.strip() and not is_default)
            return has_text or has_inherited

        v1_filled = is_filled(self.i_v1, tr_ui("creator.variant_placeholder_1", "Variante 1"))
        self.i_v2.setVisible(v1_filled)
        if hasattr(self, 'row_v2') and self.row_v2 is not None and not sip.isdeleted(self.row_v2):
            self.row_v2.setVisible(v1_filled)
        
        v2_filled = is_filled(self.i_v2, tr_ui("creator.variant_placeholder_2", "Variante 2"))
        self.i_v3.setVisible(v1_filled and v2_filled)
        if hasattr(self, 'row_v3') and self.row_v3 is not None and not sip.isdeleted(self.row_v3):
            self.row_v3.setVisible(v1_filled and v2_filled)

    def set_repertoire_elo(self, elo_cat):
        """Updates the active Lichess Elo category in CreatorWindow and refreshes the UI and enrichment."""
        internal_cat = get_elo_internal(elo_cat) if elo_cat else None
        if not internal_cat or internal_cat not in ["low", "mid", "high", "masters"]:
            return
        
        # Disconnect running enrichment threads to avoid race condition with previous Elo
        if hasattr(self, 'enrichment_queue'):
            self.enrichment_queue.clear()
        if hasattr(self, 'enrichment_threads'):
            for t in list(self.enrichment_threads):
                try:
                    t.finished_signal.disconnect()
                except Exception:
                    pass
            self.enrichment_threads.clear()

        # Update combo box without double-triggering signals
        if hasattr(self, 'combo_lichess_cat'):
            was_blocked = self.combo_lichess_cat.signalsBlocked()
            self.combo_lichess_cat.blockSignals(True)
            self.combo_lichess_cat.setCurrentText(internal_cat)
            self.combo_lichess_cat.blockSignals(was_blocked)

        # Update display label
        if hasattr(self, 'lbl_lichess_cat_display'):
            self.lbl_lichess_cat_display.setText(
                tr_ui("creator.db_label", "Datenbank: {elo}", elo=get_elo_display(internal_cat))
            )

        # Keep primary analysis DB selector synced with repertoire Elo
        if hasattr(self, 'primary_db_card'):
            self.primary_db_card.set_category(internal_cat, block_signals=True)

        # Clear cache in backend so old Elo cached stats are flushed
        if hasattr(self, 'backend') and self.backend:
            self.backend.clear_cache()

        # Refresh the UI for current FEN
        if hasattr(self, 'update_ui_from_fen'):
            self.update_ui_from_fen()
        if hasattr(self, 'update_hole_data_warning'):
            self.update_hole_data_warning()

        # Trigger enrichment for current position with new Elo category
        if hasattr(self, 'board_widget') and self.board_widget and hasattr(self.board_widget, 'board') and self.board_widget.board:
            fen = self.board_widget.board.fen()
            self.trigger_background_enrichment(fen)

    def _load_saved_comment_lang_or_autoselect(self):
        """Loads the last used comment language for this repertoire, or auto-detects from comments."""
        if not self.backend or not self.backend.active_repo_name:
            return

        saved_lang = self.backend.get_meta("creator_last_comment_lang", None) if hasattr(self.backend, "get_meta") else None
        if isinstance(saved_lang, str) and saved_lang.strip():
            resolved = saved_lang.strip().lower()
        else:
            from opening_fenix.core.chess_text import resolve_auto_comment_language
            from opening_fenix.core.paths import get_repertoire_db_path
            from opening_fenix.core.services.repertoire_core_service import (
                _fetch_repertoire_comment_language_data_fast,
            )

            repo_name = self.backend.active_repo_name
            is_test = bool(getattr(self.backend, "is_test", False))
            db_path = get_repertoire_db_path(repo_name, is_test=is_test)
            available_langs, comment_stats = _fetch_repertoire_comment_language_data_fast(
                repo_name, db_path=db_path
            )
            repo_meta_lang = self.backend.get_meta("comment_language", None) if hasattr(self.backend, "get_meta") else None
            notation_lang = self.get_notation_lang() if hasattr(self, "get_notation_lang") else "de"
            resolved = resolve_auto_comment_language(
                app_lang=notation_lang,
                available_langs=available_langs,
                repo_meta_lang=repo_meta_lang,
                fallback_lang=notation_lang or "de",
                comment_stats=comment_stats,
            )

        self.active_comment_lang = resolved
        if getattr(self, "dual_comment_mode", False):
            self.dual_comment_mode = False
            if hasattr(self, "dual_bridge_bar"):
                self.dual_bridge_bar.setVisible(False)
            if hasattr(self, "txt_c_dual"):
                self.txt_c_dual.setVisible(False)
        if hasattr(self, "btn_lang_comment") and self.btn_lang_comment is not None:
            self.update_comment_lang_button_style()
        self._update_variant_inputs_display()
        self._refresh_spell_checkers()

    def _load_saved_elo_or_autoselect(self):
        """Loads the last used ELO category from DB, or auto-selects based on description."""
        if not self.backend or not self.backend.session:
            return
            
        current_elo_meta = self.backend.session.query(Metadata).filter_by(key="elo").first()
        if not current_elo_meta:
             current_elo_meta = self.backend.session.query(Metadata).filter_by(key="lichess_elo").first()
             
        if current_elo_meta and current_elo_meta.value:
            # If there's a comma-separated list, take the first valid entry
            vals = [v.strip() for v in current_elo_meta.value.split(",")]
            for v in vals:
                internal_v = get_elo_internal(v)
                if internal_v in ["low", "mid", "high", "masters"]:
                    self.set_repertoire_elo(internal_v)
                    return # Successfully loaded from DB

        # If we reach here, there was no saved metadata, so we autoselect
        self._autoselect_elo_range()

    def _autoselect_elo_range(self):
        if not self.backend:
            return
        desc = self.backend.get_repertoire_description()
        if not desc or not isinstance(desc, str):
            return
        
        desc_lower = desc.lower()
        
        # Use regex to avoid "word-within-a-word" false positives
        if re.search(r'\bmasters?\b', desc_lower):
            self.set_repertoire_elo("masters")
        elif re.search(r'\bhigh\b', desc_lower):
            self.set_repertoire_elo("high")
        elif re.search(r'\b(mid|medium)\b', desc_lower):
            self.set_repertoire_elo("mid")
        elif re.search(r'\blow\b', desc_lower):
            self.set_repertoire_elo("low")


    def on_engine_move_double_click(self, row, column):
        it = self.table_engine.item(row, 2)
        if it:
            uci = it.data(Qt.ItemDataRole.UserRole)
            if uci:
                self.save_current_details_now()
                try:
                    move = chess.Move.from_uci(uci)
                    if move in self.board_widget.board.legal_moves:
                        san = self.board_widget.board.san(move)
                        fen = self.board_widget.board.fen()
                        is_cap = self.board_widget.board.is_capture(move)
                        self.board_widget.board.push(move)
                        self.board_widget.repaint()
                        self.play_sound("capture" if is_cap else "move")
                        self.backend.add_move(fen, move.uci(), san)
                        if hasattr(self, "remove_resolved_hole_move"):
                            self.remove_resolved_hole_move(fen, move.uci(), san)
                        self.update_ui_from_fen()
                        self._schedule_board_move_enrichment(self.board_widget.board.fen())
                except Exception:
                    pass

    def _fit_small_combo(self, combo: QComboBox, min_sample: str = "88", min_width: int = 0) -> None:
        """Sizes a SmallCombo to its widest item using QFontMetrics so digits never clip across DPIs."""
        le = combo.lineEdit()
        if le is not None:
            le.setTextMargins(0, 0, 0, 0)
        measure_font = QFont("Segoe UI")
        measure_font.setPixelSize(max(12, scale(14)))
        fm = QFontMetrics(measure_font)
        max_text_w = fm.horizontalAdvance(min_sample)
        for i in range(combo.count()):
            w = fm.horizontalAdvance(combo.itemText(i))
            if w > max_text_w:
                max_text_w = w
        chrome_pad = max(16, scale(18))
        floor_w = min_width if min_width > 0 else max(38, scale(40))
        combo.setFixedWidth(max(floor_w, max_text_w + chrome_pad))

    def adjust_engine_columns(self):
        if not hasattr(self, 'table_engine'):
            return
        total_width = self.table_engine.viewport().width()
        if total_width <= 0:
            return

        lbl_score = tr_ui("creator.engine_col_score", "Bewertung")
        lbl_depth = tr_ui("creator.engine_col_depth", "Tiefe")
        lbl_move = tr_ui("creator.engine_col_move", "Zug")

        layout_key = (total_width, lbl_score, lbl_depth, lbl_move)
        if getattr(self, "_engine_col_layout_key", None) == layout_key:
            return
        self._engine_col_layout_key = layout_key

        # Determine dynamic font size based on width
        if total_width < scale(200):
            fs = 9.5
        elif total_width < scale(240):
            fs = 10.5
        elif total_width < scale(280):
            fs = 11.5
        else:
            fs = 12.5

        font = self.table_engine.font()
        if font.pointSizeF() != float(fs):
            font.setPointSizeF(float(fs))
            self.table_engine.setFont(font)

        header = self.table_engine.horizontalHeader()
        header_font = header.font()
        if header_font.pointSizeF() != float(fs):
            header_font.setPointSizeF(float(fs))
            header.setFont(header_font)

        # Measure actual resolved fonts (reflecting CSS pixelSize) so no language clips
        actual_cell_font = self.table_engine.font()
        bold_header_font = QFont(header.font())
        bold_header_font.setBold(True)
        fm_hdr = QFontMetrics(bold_header_font, header)
        fm_cell = QFontMetrics(actual_cell_font, self.table_engine)
        col_pad = max(scale(20), scale(6) * 2 + scale(8))

        self.table_engine.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.table_engine.verticalHeader().setDefaultSectionSize(max(scale(28), fm_cell.height() + scale(10)))

        full_w_eval = max(fm_hdr.horizontalAdvance(lbl_score), fm_cell.horizontalAdvance("+12.34")) + col_pad
        full_w_depth = max(fm_hdr.horizontalAdvance(lbl_depth), fm_cell.horizontalAdvance("99")) + col_pad

        # Automatically switch to compact labels if full localized headers would squeeze the Move column
        if (full_w_eval + full_w_depth) > int(total_width * 0.60):
            lbl_score_short = tr_ui("creator.engine_col_score_short", "Eval")
            lbl_depth_short = tr_ui("creator.engine_col_depth_short", "T")
            lbl_move_short = tr_ui("creator.engine_col_move_short", "Zug")
            labels = [lbl_score_short, lbl_depth_short, lbl_move_short]
            w_eval = max(fm_hdr.horizontalAdvance(lbl_score_short), fm_cell.horizontalAdvance("+12.34")) + col_pad
            w_depth = max(fm_hdr.horizontalAdvance(lbl_depth_short), fm_cell.horizontalAdvance("99")) + col_pad
        else:
            labels = [lbl_score, lbl_depth, lbl_move]
            w_eval = full_w_eval
            w_depth = full_w_depth

        current_labels = [
            self.table_engine.horizontalHeaderItem(i).text()
            for i in range(3)
            if self.table_engine.horizontalHeaderItem(i)
        ]
        if current_labels != labels:
            self.table_engine.setHorizontalHeaderLabels(labels)
        for _c in range(3):
            _hi = self.table_engine.horizontalHeaderItem(_c)
            if _hi:
                if _c == 2:
                    _hi.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                else:
                    _hi.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

        w_eval = max(w_eval, header.sectionSizeHint(0) + scale(6))
        w_depth = max(w_depth, header.sectionSizeHint(1) + scale(6))

        header.blockSignals(True)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table_engine.setColumnWidth(0, w_eval)
        self.table_engine.setColumnWidth(1, w_depth)
        header.blockSignals(False)

    def _play_common_move_uci(self, uci):
        if uci:
            self.save_current_details_now()
            try:
                move = chess.Move.from_uci(uci)
                if move in self.board_widget.board.legal_moves:
                    san = self.board_widget.board.san(move)
                    fen = self.board_widget.board.fen()
                    is_cap = self.board_widget.board.is_capture(move)
                    self.board_widget.board.push(move)
                    self.board_widget.repaint()
                    self.play_sound("capture" if is_cap else "move")
                    self.backend.add_move(fen, move.uci(), san)
                    if hasattr(self, "remove_resolved_hole_move"):
                        self.remove_resolved_hole_move(fen, move.uci(), san)
                    self.update_ui_from_fen()
                    self._schedule_board_move_enrichment(self.board_widget.board.fen())
            except Exception:
                pass

    def on_common_move_double_click(self, row, column):
        item = self.table_common_moves.item(row, 0)
        if item:
            self._play_common_move_uci(item.data(Qt.ItemDataRole.UserRole))

    def resize_common_moves_columns(self):
        if hasattr(self, 'primary_db_card'):
            self.primary_db_card.resize_columns()
        if hasattr(self, 'secondary_db_card') and not self.secondary_db_card.isHidden():
            self.secondary_db_card.resize_columns()

    def _on_primary_db_changed(self, internal_cat: str):
        self._refresh_analysis_databases()

    def _on_secondary_db_changed(self, internal_cat: str):
        if hasattr(self, 'config') and self.config is not None:
            self.config["analysis_second_db_elo"] = str(internal_cat)
            if hasattr(self, 'save_config'):
                self.save_config()
        self._refresh_analysis_databases()

    def _toggle_second_db(self):
        if not hasattr(self, 'secondary_db_card'):
            return
        new_visible = self.secondary_db_card.isHidden()
        self.secondary_db_card.setVisible(new_visible)
        if hasattr(self, 'primary_db_card'):
            self.primary_db_card.set_second_db_open(new_visible)
        if hasattr(self, 'config') and self.config is not None:
            self.config["analysis_second_db_enabled"] = new_visible
            self.config["analysis_second_db_elo"] = self.secondary_db_card.current_category()
            if hasattr(self, 'save_config'):
                self.save_config()
        if new_visible:
            if hasattr(self, 'db_splitter'):
                total_h = max(self.db_splitter.height(), scale(240))
                self.db_splitter.setSizes([total_h // 2, total_h // 2])
            self._refresh_analysis_databases()
            self.secondary_db_card.resize_columns()

    def _hide_second_db(self):
        if not hasattr(self, 'secondary_db_card'):
            return
        self.secondary_db_card.setVisible(False)
        if hasattr(self, 'primary_db_card'):
            self.primary_db_card.set_second_db_open(False)
        if hasattr(self, 'config') and self.config is not None:
            self.config["analysis_second_db_enabled"] = False
            if hasattr(self, 'save_config'):
                self.save_config()

    def _on_db_token_setup_requested(self):
        """Open LichessTokenDialog directly from an empty DB card and retry loading on save."""
        from opening_fenix.gui.dialogs.lichess_token_dialog import LichessTokenDialog
        from opening_fenix.core.services.lichess_service import is_valid_token_string

        current_token = (self.config or {}).get("lichess_token", "") if hasattr(self, "config") else ""
        dlg = LichessTokenDialog(self, current_token=current_token)
        if dlg.exec():
            new_token = dlg.get_token()
            if hasattr(self, "config") and self.config is not None:
                self.config["lichess_token"] = new_token
                if hasattr(self, "save_config"):
                    self.save_config()
            if is_valid_token_string(new_token):
                if hasattr(self, "_lichess_live_fetched"):
                    self._lichess_live_fetched.clear()
                for card in self._visible_db_cards():
                    if card.table.rowCount() == 0:
                        self._on_manual_db_fetch(card.current_category())

    def _on_manual_db_fetch(self, elo_category: str):
        if not getattr(self, 'backend', None) or not self.backend.active_repo_name:
            return
        fen = ""
        if getattr(self, 'board_widget', None) and getattr(self.board_widget, 'board', None):
            fen = self.board_widget.board.fen()
        clean_fen = " ".join(fen.strip().split()[:4]) if fen else ""
        if not clean_fen:
            return
        key = (clean_fen, elo_category)
        if hasattr(self, '_lichess_live_fetched'):
            self._lichess_live_fetched.discard(key)
        if hasattr(self, '_lichess_live_pending'):
            self._lichess_live_pending.add(key)
        for card in self._visible_db_cards():
            if card.current_category() == elo_category:
                card.set_loading(True)
        self._dispatch_live_db_fetches()

    def _visible_db_cards(self):
        cards = []
        if hasattr(self, 'primary_db_card'):
            cards.append(self.primary_db_card)
        if hasattr(self, 'secondary_db_card') and not self.secondary_db_card.isHidden():
            cards.append(self.secondary_db_card)
        return cards

    def _schedule_live_db_fetch(self, fen: str, elo_category: str):
        import os
        if os.environ.get("OPENING_FENIX_NO_LIVE_LICHESS"):
            return
        if not getattr(self, 'backend', None) or not self.backend.active_repo_name:
            return
        if not self.isVisible():
            return
        clean_fen = " ".join(fen.strip().split()[:4]) if fen else ""
        if not clean_fen:
            return
        key = (clean_fen, elo_category)
        fetched = getattr(self, '_lichess_live_fetched', None)
        pending = getattr(self, '_lichess_live_pending', None)
        timer = getattr(self, '_lichess_live_timer', None)
        if fetched is None or pending is None or timer is None:
            return
        if key in fetched or key in pending:
            return
        pending.add(key)
        timer.start()

    def _dispatch_live_db_fetches(self):
        if not getattr(self, 'backend', None) or not self.backend.active_repo_name:
            return
        pending = getattr(self, '_lichess_live_pending', None)
        if not pending:
            return
        if self._is_board_dragging():
            timer = getattr(self, '_lichess_live_timer', None)
            if timer is not None:
                timer.start(150)
            return

        cur_fen = ""
        if getattr(self, 'board_widget', None) and getattr(self.board_widget, 'board', None):
            cur_fen = " ".join(self.board_widget.board.fen().strip().split()[:4])

        # Drop stale intermediate FENs from rapid move entry; only fetch for the current board FEN
        batch = [(f, cat) for (f, cat) in list(pending) if not cur_fen or f == cur_fen]
        pending.clear()
        if not batch:
            return

        repo_name = self.backend.active_repo_name
        threads = getattr(self, '_lichess_live_threads', None)
        if threads is None:
            return

        # Prune finished threads and cap concurrency to avoid SQLite write lock contention
        alive_threads = [
            th for th in threads
            if (not isinstance(th, sip.simplewrapper) or not sip.isdeleted(th)) and th.isRunning()
        ]
        threads[:] = alive_threads
        max_concurrent = 3
        available_slots = max(0, max_concurrent - len(alive_threads))
        if available_slots == 0:
            pending.update(batch)
            timer = getattr(self, '_lichess_live_timer', None)
            if timer is not None:
                timer.start(200)
            return
        if len(batch) > available_slots:
            overflow = batch[available_slots:]
            batch = batch[:available_slots]
            pending.update(overflow)
            timer = getattr(self, '_lichess_live_timer', None)
            if timer is not None:
                timer.start(200)

        token = (self.config or {}).get("lichess_token") if hasattr(self, "config") else None

        for clean_fen, elo_cat in batch:
            t = _cw_mod().LichessPositionFetchThread(repo_name, clean_fen, elo_cat, token=token)

            def _on_done(success, msg, c_fen, cat, thread=t):
                if hasattr(self, '_lichess_live_threads') and thread in self._lichess_live_threads:
                    self._lichess_live_threads.remove(thread)
                if hasattr(self, '_lichess_live_fetched'):
                    self._lichess_live_fetched.add((c_fen, cat))
                if success and msg == "fetched":
                    if hasattr(self, 'backend') and self.backend:
                        self.backend.clear_cache(graph_changed=False)
                # Guard against stale/deleted widgets
                try:
                    cur_f = ""
                    if getattr(self, 'board_widget', None) and getattr(self.board_widget, 'board', None):
                        cur_f = " ".join(self.board_widget.board.fen().strip().split()[:4])
                    if cur_f != c_fen:
                        return
                    if not success:
                        for card in self._visible_db_cards():
                            if card.current_category() == cat:
                                card.set_error_state(msg)
                    elif hasattr(self, 'primary_db_card') and self.primary_db_card:
                        if self._is_board_dragging():
                            self._deferred_db_refresh = True
                        else:
                            self._refresh_analysis_databases(allow_live_fetch=False)
                except RuntimeError:
                    pass

            t.finished_signal.connect(_on_done)
            if hasattr(t, "finished") and hasattr(t, "deleteLater"):
                t.finished.connect(t.deleteLater)
            threads.append(t)
            t.start(QThread.Priority.LowPriority)

    def _refresh_analysis_databases(self, fen=None, candidates=None, allow_live_fetch: bool = True):
        if not hasattr(self, 'primary_db_card') or not getattr(self, 'backend', None):
            return
        if fen is None:
            if getattr(self, 'board_widget', None) and getattr(self.board_widget, 'board', None):
                fen = self.board_widget.board.fen()
            else:
                fen = ""
        if candidates is None:
            candidates = self.backend.get_candidate_moves(fen) if fen else []
        repertoire_ucis = {c.get('uci') for c in (candidates or []) if c.get('uci')}
        lang = self.get_notation_lang() if hasattr(self, 'get_notation_lang') else "de"
        clean_fen = " ".join(fen.strip().split()[:4]) if fen else ""

        cards = self._visible_db_cards()
        categories_to_ensure = []
        fetched_set = getattr(self, '_lichess_live_fetched', set())

        for card in cards:
            cat = card.current_category()
            if cat not in categories_to_ensure:
                categories_to_ensure.append(cat)
            common_moves = self.backend.get_lichess_common_moves(fen, cat) if fen else []
            total_games = sum(m.get('total', 0) for m in common_moves)
            is_fetching = (
                allow_live_fetch
                and not common_moves
                and bool(clean_fen)
                and (clean_fen, cat) not in fetched_set
                and self.isVisible()
                and bool(self.backend.active_repo_name)
            )
            card.set_loading(is_fetching)
            card.populate(common_moves, total_games, repertoire_ucis, lang)
            if is_fetching:
                self._schedule_live_db_fetch(fen, cat)

        # Also auto-fetch the repertoire's defined Elo if neither open DB covers it
        if allow_live_fetch and clean_fen and self.isVisible() and bool(self.backend.active_repo_name):
            rep_elo = self.combo_lichess_cat.currentText() if hasattr(self, 'combo_lichess_cat') else ""
            if rep_elo and rep_elo not in categories_to_ensure and (clean_fen, rep_elo) not in fetched_set:
                rep_moves = self.backend.get_lichess_common_moves(fen, rep_elo)
                if not rep_moves:
                    self._schedule_live_db_fetch(fen, rep_elo)

    def _is_board_dragging(self) -> bool:
        bw = getattr(self, "board_widget", None)
        return bool(bw is not None and isinstance(getattr(bw, "dragging_piece", None), chess.Piece))

    def _on_board_drag_finished(self):
        if not self._is_ui_valid() or self._is_board_dragging():
            return

        deferred_eng_fen = getattr(self, "_deferred_engine_analysis_fen", None)
        self._deferred_engine_analysis_fen = None
        if deferred_eng_fen:
            cur_fen = (
                self.board_widget.board.fen()
                if getattr(self, "board_widget", None) and getattr(self.board_widget, "board", None)
                else ""
            )
            if deferred_eng_fen == cur_fen:
                self._run_debounced_engine_analysis(fen_override=deferred_eng_fen)

        deferred_out = getattr(self, "_deferred_engine_output", None)
        self._deferred_engine_output = None
        if deferred_out is not None:
            self.update_engine_output(deferred_out)

        deferred_fin = getattr(self, "_deferred_engine_finished", None)
        self._deferred_engine_finished = None
        if deferred_fin is not None:
            fen, depth, lines = deferred_fin
            self.on_engine_analysis_finished(fen, depth, lines)

        deferred_cloud = getattr(self, "_deferred_cloud_eval", None)
        self._deferred_cloud_eval = None
        if deferred_cloud is not None:
            fen, request_id, result = deferred_cloud
            self._on_cloud_eval_ready(fen, request_id, result)

        deferred_db = getattr(self, "_deferred_db_refresh", False)
        self._deferred_db_refresh = False
        if deferred_db and hasattr(self, "primary_db_card") and self.primary_db_card:
            self._refresh_analysis_databases(allow_live_fetch=False)

    def _schedule_engine_analysis(self, fen: str, delay_ms: int = 160):
        """Debounces Stockfish & cloud eval restarts during rapid move entry."""
        if not hasattr(self, "_engine_analysis_debounce_timer") or self._engine_analysis_debounce_timer is None:
            self._engine_analysis_debounce_timer = QTimer(self)
            self._engine_analysis_debounce_timer.setSingleShot(True)
            self._engine_analysis_debounce_timer.timeout.connect(self._run_debounced_engine_analysis)
        self._pending_engine_analysis_fen = fen
        self._engine_analysis_debounce_timer.start(delay_ms)

    def _run_debounced_engine_analysis(self, fen_override: Optional[str] = None):
        if not self._is_ui_valid() or not getattr(self, "engine_thread", None):
            return
        fen = fen_override or getattr(self, "_pending_engine_analysis_fen", None)
        if not fen:
            return
        cur_fen = (
            self.board_widget.board.fen()
            if getattr(self, "board_widget", None) and getattr(self.board_widget, "board", None)
            else ""
        )
        if cur_fen and fen != cur_fen:
            return
        if self._is_board_dragging():
            self._deferred_engine_analysis_fen = fen
            return
        if hasattr(self, "btn_engine_toggle") and self.btn_engine_toggle.isChecked():
            self._request_engine_analysis(fen)
        else:
            self.engine_thread.set_position(fen)

    def on_board_move(self, move):
        if not self.backend.active_repo_name: return
        self.save_current_details_now()
        
        # Evaluate FEN BEFORE pushing the move
        from_fen = self.board_widget.board.fen()
        s = self.board_widget.board.san(move)
        is_cap = 'x' in s
        
        self.board_widget.board.push(move)
        self.play_sound("capture" if is_cap else "move")
        
        self.backend.add_move(from_fen, move.uci(), s)
        if hasattr(self, "remove_resolved_hole_move"):
            self.remove_resolved_hole_move(from_fen, move.uci(), s)
        self.update_ui_from_fen(defer_engine=True)
        self._schedule_board_move_enrichment(self.board_widget.board.fen())

    def _schedule_board_move_enrichment(self, fen):
        """Debounces background enrichment during active move input (750ms) to avoid CPU churn and SQLite write locks."""
        if not hasattr(self, '_move_enrichment_timer'):
            self._move_enrichment_timer = QTimer(self)
            self._move_enrichment_timer.setSingleShot(True)
            self._move_enrichment_timer.timeout.connect(self._on_move_enrichment_timeout)
        self._pending_move_enrichment_fen = fen
        self._move_enrichment_timer.start(750)

    def _on_move_enrichment_timeout(self):
        fen = getattr(self, '_pending_move_enrichment_fen', None)
        if fen:
            self.trigger_background_enrichment(fen)

    def trigger_background_enrichment(self, fen):
        """
        Queues the given FEN for background enrichment (Lichess data, engine analysis,
        and local priority scores) using a single-worker queue to prevent CPU starvation
        and SQLite write lock contention.
        """
        if not self.backend or not self.backend.active_repo_name:
            return
        if not hasattr(self, 'enrichment_queue'):
            self.enrichment_queue = []
        if not hasattr(self, '_enrichment_queue_set'):
            self._enrichment_queue_set = set()
        if not hasattr(self, 'enrichment_threads'):
            self.enrichment_threads = []

        clean_fen = " ".join(fen.strip().split()[:4]) if fen else ""
        if not clean_fen:
            return

        # Check if currently running for this FEN
        for t in self.enrichment_threads:
            if getattr(t, "fen", None) and " ".join(t.fen.strip().split()[:4]) == clean_fen:
                return

        # O(1) duplicate check against queued FENs
        if clean_fen in self._enrichment_queue_set:
            return

        self.enrichment_queue.append(fen)
        self._enrichment_queue_set.add(clean_fen)
        self._process_next_enrichment()

    def _process_next_enrichment(self):
        """Processes the next FEN in the enrichment queue if no enrichment thread is currently active."""
        if not hasattr(self, 'enrichment_threads'):
            self.enrichment_threads = []
        if not hasattr(self, 'enrichment_queue'):
            self.enrichment_queue = []

        # Ensure only 1 worker thread runs at a time
        if self.enrichment_threads:
            running = [
                t for t in self.enrichment_threads
                if (not isinstance(t, sip.simplewrapper) or not sip.isdeleted(t)) and t.isRunning()
            ]
            self.enrichment_threads = running
            if running:
                return

        if not self.enrichment_queue:
            return

        if self._is_board_dragging():
            QTimer.singleShot(150, self._process_next_enrichment)
            return

        if not self.backend or not self.backend.active_repo_name:
            self.enrichment_queue.clear()
            if hasattr(self, '_enrichment_queue_set'):
                self._enrichment_queue_set.clear()
            return

        if isinstance(self.enrichment_queue, collections.deque):
            fen = self.enrichment_queue.popleft()
        else:
            fen = self.enrichment_queue.pop(0)
        if hasattr(self, '_enrichment_queue_set') and fen:
            self._enrichment_queue_set.discard(" ".join(fen.strip().split()[:4]))
        ep = self.config.get("engine_path")
        cat = self.combo_lichess_cat.currentText() if hasattr(self, "combo_lichess_cat") else "high"

        t = _cw_mod().BackgroundEnrichmentThread(self.backend.active_repo_name, fen, cat, ep, 10)

        def on_finished(success, msg, thread=t):
            if thread in self.enrichment_threads:
                self.enrichment_threads.remove(thread)
            if success:
                if hasattr(self, 'backend') and self.backend:
                    self.backend.clear_cache(graph_changed=False)
                if not self.enrichment_queue:
                    if getattr(getattr(self, 'board_widget', None), 'dragging_piece', None) is not None:
                        if hasattr(self, 'refresh_candidate_moves_table'):
                            QTimer.singleShot(100, self.refresh_candidate_moves_table)
                    elif hasattr(self, 'refresh_candidate_moves_table'):
                        self.refresh_candidate_moves_table()
                    elif hasattr(self, 'update_ui_from_fen'):
                        self.update_ui_from_fen()
            # Process next position sequentially with a short breather for UI event loop
            QTimer.singleShot(50, self._process_next_enrichment)

        t.finished_signal.connect(on_finished)
        if hasattr(t, "finished") and hasattr(t, "deleteLater"):
            t.finished.connect(t.deleteLater)
        self.enrichment_threads.append(t)
        t.start(QThread.Priority.LowPriority)

    def _build_back_parents_menu(self, parents):
        """Build the transposition Back menu, placing and highlighting the incoming move first."""
        last_move_uci = None
        prev_fen_4 = None
        if getattr(self, "board_widget", None) and getattr(self.board_widget, "board", None) and self.board_widget.board.move_stack:
            last_move_uci = self.board_widget.board.peek().uci()
            board_copy = self.board_widget.board.copy(stack=True)
            board_copy.pop()
            prev_fen_4 = " ".join(board_copy.fen().strip().split()[:4])

        def _is_current_parent(parent):
            if not last_move_uci:
                return False
            p_uci = parent.get("move_uci")
            p_fen_4 = " ".join((parent.get("parent_fen") or "").strip().split()[:4])
            return p_uci == last_move_uci and (not prev_fen_4 or p_fen_4 == prev_fen_4)

        ordered_parents = sorted(parents, key=lambda p: 0 if _is_current_parent(p) else 1)
        notation_lang = self.get_notation_lang() if hasattr(self, "get_notation_lang") else "en"

        menu = BackParentsMenu(self, anchor_button=getattr(self, "btn_back", None))
        menu.setStyleSheet(self.styleSheet())
        for parent in ordered_parents:
            p_fen = parent['parent_fen']
            p_san = parent['move_san']
            p_uci = parent.get('move_uci')
            disp_san = localize_san(p_san, notation_lang)

            if _is_current_parent(parent):
                label = tr_ui("creator.back_menu_move_from_current", "✓ Zug aus: {move} (aktuell)", move=disp_san)
                action = menu.addAction(label)
                font = action.font()
                font.setBold(True)
                action.setFont(font)
                action.setData("current")
                menu.setDefaultAction(action)
                action.triggered.connect(lambda checked=False: self.go_back(select_return_move=True))
            else:
                label = tr_ui("creator.back_menu_move_from", "Zug aus: {move}", move=disp_san)
                action = menu.addAction(label)
                action.triggered.connect(
                    lambda checked=False, p=p_fen, s=p_san, u=p_uci: self._on_back_action_triggered(p, s, u)
                )
        return menu

    def on_back_button_clicked(self):
        self.save_current_details_now()
        current_fen = self.board_widget.board.fen()
        parents = self.backend.get_parent_moves_for_fen(current_fen)
        
        if len(parents) == 0:
            self.go_back()
        elif len(parents) == 1:
            parent = parents[0]
            self._pending_back_select_uci = parent.get('move_uci')
            self._pending_back_select_fen = " ".join(parent['parent_fen'].strip().split()[:4])
            self.play_sound("capture" if 'x' in parent['move_san'] else "move")
            self.set_board_to_fen(parent['parent_fen'])
        else:
            menu = self._build_back_parents_menu(parents)
            chosen = menu.exec(self.btn_back.mapToGlobal(QPoint(0, self.btn_back.height())))
            if chosen is None and getattr(menu, "reclicked_anchor", False):
                default_action = menu.defaultAction()
                if default_action is not None:
                    default_action.trigger()
                elif (
                    getattr(self, "board_widget", None)
                    and getattr(self.board_widget, "board", None)
                    and self.board_widget.board.move_stack
                ):
                    self.go_back()

    def _on_back_action_triggered(self, parent_fen, move_san, move_uci=None):
        self._pending_back_select_uci = move_uci
        self._pending_back_select_fen = " ".join(parent_fen.strip().split()[:4])
        self.play_sound("capture" if 'x' in move_san else "move")
        self.set_board_to_fen(parent_fen)

    def go_back(self, select_return_move=False):
        self.save_current_details_now()
        if len(self.board_widget.board.move_stack) > 0:
            last_move = self.board_widget.board.peek()
            undone_uci = last_move.uci()
            is_cap = self.board_widget.board.is_capture(last_move)
            self.board_widget.board.pop()
            if select_return_move:
                self._pending_back_select_uci = undone_uci
                self._pending_back_select_fen = " ".join(self.board_widget.board.fen().strip().split()[:4])
            self.board_widget.update()
            self.play_sound("capture" if is_cap else "move")
            self.update_ui_from_fen()

    def go_start(self):
        self.save_current_details_now()
        self.board_widget.board.reset()
        self.board_widget.update()
        self.play_sound("move")
        self.update_ui_from_fen()

    def go_forward(self):
        it = self.tree_widget.currentItem()
        if not it: it = self.tree_widget.topLevelItem(0)
        if it: self.on_tree_click(it, 0)

    def set_board_to_fen(self, fen):
        self.save_current_details_now()
        res = self.backend.get_path_to_fen(fen)
        if isinstance(res, tuple) and len(res) == 2:
            rf, ms = res
        else:
            rf, ms = None, []
        
        from opening_fenix.core.logger import logger
        def _safe_full_fen(f_str):
            parts = f_str.strip().split()
            if len(parts) == 4:
                return f"{f_str.strip()} 0 1"
            return f_str

        if not rf:
            logger.info(f"Creator: Could not find path to FEN {fen}. Attempting direct set.")
            try:
                self.board_widget.board.set_fen(_safe_full_fen(fen))
            except Exception as e:
                logger.error(f"Creator: Direct FEN set failed: {e}")
        else:
            # Always replay from the standard starting position so that
            # board.fullmove_number is correct for the candidate-moves header.
            # get_path_to_fen traces back through the highest-priority incoming
            # moves; if it reached the real chess starting position, rf will match
            # and the replay gives the right move number.  If it stopped at an
            # island (priority fix ensures this is now rare), we detect the
            # mismatch below and fall back to a direct FEN set.
            start_fen_4 = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq -"
            root_fen_4 = " ".join(rf.split(" ")[:4])
            if root_fen_4 == start_fen_4:
                self.board_widget.board = chess.Board()  # guarantees fullmove_number=1
            else:
                self.board_widget.board = chess.Board(_safe_full_fen(rf))
            
            push_ok = True
            for u in ms:
                try:
                    self.board_widget.board.push(chess.Move.from_uci(u))
                except Exception as e:
                    logger.error(f"Creator: Failed to push move {u} during navigation: {e}")
                    push_ok = False
                    break
            
            # Safety check: verify we landed on the intended position.
            # A mismatch means get_path_to_fen took a wrong transposition route
            # (e.g. through an island with a now-zero priority score).  Fall back
            # to a direct FEN set so at least the correct position is shown
            # (move number will show as 1, but the position itself is right).
            if push_ok:
                reached_fen_4 = " ".join(self.board_widget.board.fen().split(" ")[:4])
                target_fen_4 = " ".join(fen.strip().split(" ")[:4])
                if reached_fen_4 != target_fen_4:
                    logger.warning(
                        f"Creator: Path navigation reached wrong position "
                        f"({reached_fen_4} != {target_fen_4}). Falling back to direct FEN."
                    )
                    try:
                        self.board_widget.board.set_fen(_safe_full_fen(fen))
                    except Exception as e:
                        logger.error(f"Creator: Direct FEN fallback failed: {e}")
        
        self.update_ui_from_fen()

    def update_ui_from_fen(self, force_details=False, defer_engine=False):
        # Guard: Ensure UI is initialized and valid before updating
        if not self._is_ui_valid():
            return
            
        f = self.board_widget.board.fen()
        
        # Board highlight: maintain transposition preview or search highlight if still on that position,
        # otherwise clear preview and show standard last move (or None if starting pos)
        curr_fen_4 = " ".join(f.strip().split()[:4])
        t_fen = getattr(self, "_transposition_highlight_fen", None)
        t_move = getattr(self, "_transposition_highlight_move", None)
        s_fen = getattr(self, "_search_highlight_fen", None)
        s_move = getattr(self, "_search_highlight_move", None)

        if s_fen and s_move and curr_fen_4 == s_fen:
            self.board_widget.last_move = s_move
        elif t_fen and t_move and curr_fen_4 == t_fen:
            self.board_widget.last_move = t_move
        else:
            self._transposition_highlight_fen = None
            self._transposition_highlight_move = None
            self._search_highlight_fen = None
            self._search_highlight_move = None
            if len(self.board_widget.board.move_stack) > 0:
                self.board_widget.last_move = self.board_widget.board.peek()
            else:
                self.board_widget.last_move = None
        if hasattr(self.board_widget, "_invalidate_snapshot"):
            self.board_widget._invalidate_snapshot()
        self.board_widget.update()
        
        # Auto-mark for overhaul if session is active and NOT paused
        if self.overhaul_active and not self.overhaul_paused:
            self.backend.mark_position_reviewed(f)
            self.update_overhaul_progress()
        elif self.overhaul_active and hasattr(self, "_update_overhaul_current_pos_badge"):
            self._update_overhaul_current_pos_badge()

        d = self.backend.get_position_data(f)
        
        # Only update details if not currently being edited by the user to avoid overwriting typing
        if not self.details_changed or force_details:
            self.block_signals_details(True)
            self._loading_details = True
            try:
                from opening_fenix.core.utils import clean_chessbase_annotations, get_multilingual_variation_dict
                if d and isinstance(d, dict):
                    raw_v1 = str(d.get('variation_1','')) if not d.get('v1_inherited') else ""
                    raw_v2 = str(d.get('variation_2','')) if not d.get('v2_inherited') else ""
                    raw_v3 = str(d.get('variation_3','')) if not d.get('v3_inherited') else ""
                    inh_v1 = str(d.get('variation_1','')) if (d.get('v1_inherited') and d.get('variation_1')) else ""
                    inh_v2 = str(d.get('variation_2','')) if (d.get('v2_inherited') and d.get('variation_2')) else ""
                    inh_v3 = str(d.get('variation_3','')) if (d.get('v3_inherited') and d.get('variation_3')) else ""

                    self.current_position_variations = {
                        1: get_multilingual_variation_dict(raw_v1),
                        2: get_multilingual_variation_dict(raw_v2),
                        3: get_multilingual_variation_dict(raw_v3)
                    }
                    self.current_position_inherited_variations = {
                        1: get_multilingual_variation_dict(inh_v1),
                        2: get_multilingual_variation_dict(inh_v2),
                        3: get_multilingual_variation_dict(inh_v3)
                    }
                    self.current_position_v_inherited = {
                        1: bool(d.get('v1_inherited')),
                        2: bool(d.get('v2_inherited')),
                        3: bool(d.get('v3_inherited'))
                    }
                    self._update_variant_inputs_display()

                    raw_c = str(d.get('comment',''))
                    self.current_position_comments = get_multilingual_comment_dict(raw_c)

                    # Retroactively load and display [%csl ...] and [%cal ...] tags on the chessboard!
                    self.board_widget.load_user_drawings_from_comment(raw_c)

                    if getattr(self, "dual_comment_mode", False):
                        src_text = self.current_position_comments.get(self.dual_source_lang, "")
                        tgt_text = self.current_position_comments.get(self.dual_target_lang, "")

                        eval_sym = self.get_current_position_eval_symbol(use_ui=False)
                        if eval_sym and not tgt_text and src_text:
                            tgt_text = eval_sym
                            self.current_position_comments[self.dual_target_lang] = eval_sym

                        self.txt_c.setPlainText(clean_chessbase_annotations(src_text))
                        if hasattr(self, 'txt_c_dual'):
                            self.txt_c_dual.setPlainText(clean_chessbase_annotations(tgt_text))
                    elif self.active_comment_lang == "all":
                        if self.current_position_comments:
                            formatted_all = "\n".join([f"[:{k}] {clean_chessbase_annotations(v)}" for k, v in self.current_position_comments.items()])
                            self.txt_c.setPlainText(formatted_all.strip())
                        else:
                            self.txt_c.setPlainText("")
                    else:
                        c_text = self.current_position_comments.get(self.active_comment_lang, "")
                        eval_sym = self.get_current_position_eval_symbol(use_ui=False)
                        if eval_sym and not c_text:
                            c_text = eval_sym
                            self.current_position_comments[self.active_comment_lang] = eval_sym
                        self.txt_c.setPlainText(clean_chessbase_annotations(c_text))
                else:
                    self.current_position_variations = {1: {}, 2: {}, 3: {}}
                    self.current_position_inherited_variations = {1: {}, 2: {}, 3: {}}
                    self.current_position_v_inherited = {1: False, 2: False, 3: False}
                    self._update_variant_inputs_display()
                    self.current_position_comments = {}
                    self.board_widget.clear_user_drawings(emit_signal=False)
                    self.txt_c.setPlainText("")
                    if hasattr(self, 'txt_c_dual'):
                        self.txt_c_dual.setPlainText("")
            finally:
                self._loading_details = False
            
            self.update_comment_lang_button_style()
            self.update_symbol_buttons_style(self.get_current_position_eval_symbol())
            if hasattr(self, 'btn_explanatory_comment') and self.btn_explanatory_comment is not None:
                self.btn_explanatory_comment.blockSignals(True)
                has_pos = bool(d and isinstance(d, dict) and d.get('id') is not None)
                self.btn_explanatory_comment.setEnabled(has_pos)
                self.btn_explanatory_comment.setChecked(bool(d.get('is_explanatory_comment', False)) if has_pos else False)
                self.btn_explanatory_comment.blockSignals(False)
            
            # Ensure visibility is updated after text changes
            self._update_variant_visibility()
            self._update_variation_suggestions(f)
            
            self.details_changed = False
            self.block_signals_details(False)

        pos_id = d.get("id") if isinstance(d, dict) else None
        self.refresh_candidate_moves_table(pos_id=pos_id)
        engine_is_on = bool(hasattr(self, "btn_engine_toggle") and self.btn_engine_toggle.isChecked())
        if (
            not engine_is_on
            and hasattr(self, "table_engine")
            and self.table_engine is not None
            and self.table_engine.rowCount() > 0
        ):
            displayed_fen = getattr(self, "_engine_displayed_fen", None)
            if displayed_fen is None or curr_fen_4 != displayed_fen:
                self._clear_engine_table_for_idle()
        if self.engine_thread:
            if defer_engine:
                self._schedule_engine_analysis(f)
            elif engine_is_on:
                self._request_engine_analysis(f)
            else:
                self.engine_thread.set_position(f)

    def refresh_candidate_moves_table(self, pos_id=None):
        if not self._is_ui_valid(): return
        f = self.board_widget.board.fen()
        if not f: return
        
        self.tree_widget.setUpdatesEnabled(False)
        try:
            self.tree_widget.clear()
            
            cs = self.backend.get_candidate_moves(f)
            
            repo_color = self.backend.get_repertoire_color()
            is_my_turn = True if repo_color not in ['w', 'b'] else (self.board_widget.board.turn == (repo_color == 'w'))
            if is_my_turn and len(cs) > 1:
                self.tree_widget.showColumn(5)
            else:
                self.tree_widget.hideColumn(5)
            
            cat = self.combo_lichess_cat.currentText() if hasattr(self, "combo_lichess_cat") else "high"
            common_moves = self.backend.get_lichess_common_moves(f, cat) if (f and self.backend) else []
            total_games = sum(m.get('total', 0) for m in common_moves)

            # Reach probability of the current position in the repertoire
            p_reach = 1.0
            clean_f = " ".join(f.strip().split()[:4])
            clean_root = " ".join(chess.STARTING_FEN.split()[:4])
            if clean_f != clean_root and self.backend and self.backend.session:
                target_pid = pos_id
                if target_pid is None:
                    db_p = self.backend._get_pos_by_fen(clean_f)
                    target_pid = db_p.id if db_p else None
                if target_pid is not None:
                    p = self.backend._get_pos_prio(target_pid)
                    if p > 0:
                        p_reach = p

            lvls = self.backend.get_repertoire_levels()
            l_map = {l['order']: l['name'] for l in lvls}
            large_font = QFont()
            large_font.setPixelSize(scale(16))
            board = self.board_widget.board
            move_num = board.fullmove_number
            prefix = f"{move_num}. " if board.turn == chess.WHITE else f"{move_num}... "
            
            overhaul_lvl = None
            if self.overhaul_active and not self.overhaul_paused:
                overhaul_lvl = self.combo_overhaul_level.currentData() if hasattr(self, "combo_overhaul_level") else None

            pos_prio_by_uci = {}
            for c in cs:
                nag_map = {1: "!", 2: "?", 3: "!!", 4: "??", 5: "!?", 6: "?!"}
                nag_s = f" {nag_map[c['nag']]}" if c['nag'] in nag_map else ""
                
                lang = self.get_notation_lang()
                san_text = f"{prefix}{localize_san(c['san'], lang)}{nag_s}"
                
                if self.overhaul_active and not self.overhaul_paused:
                    to_pos_id = c.get('to_pos_id')
                    move_lvl = c.get('level')
                    in_level_scope = (overhaul_lvl is None or move_lvl is None or move_lvl <= overhaul_lvl)
                    if in_level_scope and to_pos_id and self.backend.is_branch_fully_reviewed(to_pos_id, self.overhaul_start, level=overhaul_lvl):
                        san_text += "  ✅"
                
                cdict = get_multilingual_comment_dict(c['comment'])
                if self.active_comment_lang == "all":
                    if len(cdict) > 1:
                        cleaned_parts = [
                            f"[:{k}] {clean_chessbase_annotations(v)}" 
                            for k, v in cdict.items() 
                            if clean_chessbase_annotations(v)
                        ]
                        comment_disp = " ".join(cleaned_parts)
                    else:
                        raw_c = cdict.get("de", list(cdict.values())[0]) if cdict else ""
                        comment_disp = clean_chessbase_annotations(raw_c)
                else:
                    raw_c = cdict.get(self.active_comment_lang, "")
                    if not raw_c and cdict and len(cdict) == 1:
                        raw_c = list(cdict.values())[0]
                    comment_disp = clean_chessbase_annotations(raw_c)

                comment_disp = re.sub(r'\s+', ' ', comment_disp).strip()

                pos_prio_num = None
                pos_prio_str = "—"

                # 1. On opponent's turn, if priority is computed in the repertoire, use
                # normalized local conditional probability (priority / p_reach).
                # This properly accounts for rare candidate moves and back-propagation,
                # ensuring candidate moves sum consistently (e.g. 50% / 50% instead of 100% / 50%).
                if not is_my_turn and p_reach > 0:
                    prio_val = c.get('priority')
                    if prio_val is not None and prio_val > 0:
                        pos_prio_num = min(1.0, prio_val / p_reach)
                        pos_prio_str = self._format_transpos_pct(pos_prio_num * 100.0)

                # 2. Fallback: if not determined via candidate priority (e.g. player's turn,
                # or priorities not yet calculated/cached), calculate directly from Lichess common moves.
                if pos_prio_num is None:
                    pos_prio_num, pos_prio_str = self._compute_pos_prio(common_moves, total_games, c['uci'], c['san'])
                pos_prio_by_uci[c['uci']] = pos_prio_num

                prio_num = c.get('priority')
                prio_str = self._format_transpos_pct(prio_num * 100.0) if prio_num is not None else "—"

                it = SortableTreeWidgetItem([
                    san_text, 
                    prio_str, 
                    pos_prio_str, 
                    comment_disp, 
                    l_map.get(c['level'], str(c['level'])) if c['level'] > 0 else "",
                    "" 
                ])
                it.setTextAlignment(0, Qt.AlignmentFlag.AlignCenter)
                it.setTextAlignment(1, Qt.AlignmentFlag.AlignCenter)
                it.setTextAlignment(2, Qt.AlignmentFlag.AlignCenter)
                it.setTextAlignment(4, Qt.AlignmentFlag.AlignCenter)
                it.setTextAlignment(5, Qt.AlignmentFlag.AlignCenter)
                it.setData(0, Qt.ItemDataRole.UserRole, c['uci'])
                it.setData(1, Qt.ItemDataRole.UserRole, c['priority'])
                it.setData(2, Qt.ItemDataRole.UserRole, pos_prio_num)
                it.setData(0, Qt.ItemDataRole.UserRole + 1, c['id'])
                
                if c['is_repo']:
                    it.setCheckState(5, Qt.CheckState.Checked if c['is_active'] else Qt.CheckState.Unchecked)
                    it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                
                it.setFont(0, large_font)
                it.setFont(1, large_font)
                it.setFont(2, large_font)
                it.setFont(4, large_font)
                it.setTextAlignment(0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                
                if c['is_repo']:
                    for i in range(6):
                        fnt = it.font(i)
                        fnt.setBold(True)
                        it.setFont(i, fnt)
                
                if not c['is_active']:
                    for i in range(6):
                        it.setForeground(i, QBrush(QColor("gray")))
                        
                self.tree_widget.addTopLevelItem(it)
            self.tree_widget.sortItems(1, Qt.SortOrder.DescendingOrder)

            pending_uci = getattr(self, "_pending_back_select_uci", None)
            pending_fen = getattr(self, "_pending_back_select_fen", None)
            self._pending_back_select_uci = None
            self._pending_back_select_fen = None
            if pending_uci and (not pending_fen or pending_fen == clean_f):
                target_uci = pending_uci.strip().lower()
                for idx_row in range(self.tree_widget.topLevelItemCount()):
                    item = self.tree_widget.topLevelItem(idx_row)
                    item_uci = item.data(0, Qt.ItemDataRole.UserRole)
                    if isinstance(item_uci, str) and item_uci.strip().lower() == target_uci:
                        self.tree_widget.setCurrentItem(item)
                        item.setSelected(True)
                        self.tree_widget.scrollToItem(item)
                        break
        finally:
            self.tree_widget.setUpdatesEnabled(True)
        
        # Update Analysis Database Card(s)
        self._refresh_analysis_databases(f, cs)

        self.update_board_arrows(candidates=cs, pos_prio_map=pos_prio_by_uci)
        
        # --- TRANSPOSITION DETECTION (debounced badge update) ---
        idx = self.tabs.indexOf(self.tab_transpositions)
        if idx != -1:
            if self.tabs.currentIndex() == idx:
                if getattr(self, '_transpos_badge_timer', None) and self._transpos_badge_timer.isActive():
                    self._transpos_badge_timer.stop()
                outgoing_list = self.backend.find_outgoing_transpositions(f)
                total_transpos = len(outgoing_list)
                if total_transpos > 0:
                    self.tabs.tabBar().setTabTextColor(idx, QColor("#FFD700"))
                else:
                    self.tabs.tabBar().setTabTextColor(idx, QColor())  # Reset to palette default
                self.update_transpositions_tab(outgoing=outgoing_list)
            else:
                # Debounce badge color check (120ms) so rapid arrow-key scrubbing skips intermediate positions
                self._pending_transpos_badge_fen = f
                if not hasattr(self, '_transpos_badge_timer') or self._transpos_badge_timer is None:
                    self._transpos_badge_timer = QTimer(self)
                    self._transpos_badge_timer.setSingleShot(True)
                    self._transpos_badge_timer.timeout.connect(self._run_debounced_transpos_badge)
                self._transpos_badge_timer.start(120)

    def _run_debounced_transpos_badge(self):
        if not self._is_ui_valid():
            return
        fen_to_check = getattr(self, '_pending_transpos_badge_fen', None)
        if not fen_to_check:
            return
        curr_f = self.board_widget.board.fen() if hasattr(self, 'board_widget') and self.board_widget else ""
        if curr_f != fen_to_check:
            return
        out = self.backend.find_outgoing_transpositions(fen_to_check)
        t_idx = self.tabs.indexOf(self.tab_transpositions)
        if t_idx != -1:
            if len(out) > 0:
                self.tabs.tabBar().setTabTextColor(t_idx, QColor("#FFD700"))
            else:
                self.tabs.tabBar().setTabTextColor(t_idx, QColor())


    def block_signals_details(self, b):
        if not self._is_ui_valid():
            return
        self.i_v1.blockSignals(b)
        self.i_v2.blockSignals(b)
        self.i_v3.blockSignals(b)
        self.txt_c.blockSignals(b)
        if hasattr(self, 'txt_c_dual'):
            self.txt_c_dual.blockSignals(b)

    def get_current_position_eval_symbol(self, use_ui: bool = True):
        from opening_fenix.core.utils import extract_eval_symbol
        if use_ui:
            if hasattr(self, 'txt_c') and self.txt_c:
                sym = extract_eval_symbol(self.txt_c.toPlainText())
                if sym: return sym
            if hasattr(self, 'txt_c_dual') and getattr(self, 'dual_comment_mode', False) and self.txt_c_dual:
                sym = extract_eval_symbol(self.txt_c_dual.toPlainText())
                if sym: return sym
        if hasattr(self, 'current_position_comments') and self.current_position_comments:
            for val in self.current_position_comments.values():
                sym = extract_eval_symbol(val)
                if sym: return sym
        return None

    def update_symbol_buttons_style(self, active_symbol=None):
        if not hasattr(self, 'symbol_buttons'):
            return
        prev_sym = getattr(self, '_last_active_symbol_styled', _UNSET_SENTINEL := object())
        if prev_sym == active_symbol:
            return
        self._last_active_symbol_styled = active_symbol
        for s, btn in self.symbol_buttons.items():
            if active_symbol and s == active_symbol:
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background-color: {COLORS['selection_soft_bg']};
                        color: {COLORS['selection_soft_text']};
                        border: 1.5px solid {COLORS['burnt_orange']};
                        border-radius: {scale(4)}px;
                        font-weight: bold;
                        font-size: {scale(16)}px;
                        padding: 0px;
                    }}
                    QPushButton:hover {{
                        background-color: {COLORS['selection_soft_hover_bg']};
                    }}
                """)
            elif prev_sym is _UNSET_SENTINEL or s == prev_sym:
                btn.setStyleSheet("")

    def toggle_symbol(self, s: str):
        if not self._is_ui_valid(): return
        from opening_fenix.core.utils import clean_chessbase_annotations, strip_eval_symbol
        
        curr_eval = self.get_current_position_eval_symbol()
        new_eval = None if (curr_eval == s) else s
        
        self.block_signals_details(True)
        try:
            target_langs = list(self.current_position_comments.keys())
            if not target_langs:
                if getattr(self, "dual_comment_mode", False):
                    target_langs = [self.dual_source_lang, self.dual_target_lang]
                else:
                    target_langs = [self.active_comment_lang if self.active_comment_lang != "all" else "de"]

            for lang in target_langs:
                val = self.current_position_comments.get(lang, "")
                clean = strip_eval_symbol(clean_chessbase_annotations(val)).strip()
                
                import re
                tag_matches = re.findall(r'(\[%c[s|a]l [^\]]+\])', val) if val else []
                tags_part = " ".join(tag_matches) if tag_matches else ""
                if not tags_part and hasattr(self, 'board_widget'):
                    tags_part = self.board_widget.get_chessbase_annotation_tags()
                    
                if new_eval:
                    new_val = f"{clean}\n{new_eval}" if clean else new_eval
                else:
                    new_val = clean
                    
                if tags_part and new_val:
                    new_val = f"{tags_part} {new_val}".strip()
                elif tags_part:
                    new_val = tags_part
                    
                if new_val:
                    self.current_position_comments[lang] = new_val
                elif lang in self.current_position_comments:
                    del self.current_position_comments[lang]

            if getattr(self, "dual_comment_mode", False) and new_eval:
                for d_lang in [self.dual_source_lang, self.dual_target_lang]:
                    if d_lang not in self.current_position_comments:
                        self.current_position_comments[d_lang] = new_eval

            if getattr(self, "dual_comment_mode", False):
                self.txt_c.setPlainText(clean_chessbase_annotations(self.current_position_comments.get(self.dual_source_lang, "")))
                if hasattr(self, 'txt_c_dual'):
                    self.txt_c_dual.setPlainText(clean_chessbase_annotations(self.current_position_comments.get(self.dual_target_lang, "")))
            elif self.active_comment_lang == "all":
                formatted_all = "\n".join([f"[:{k}] {clean_chessbase_annotations(v)}" for k, v in self.current_position_comments.items()])
                self.txt_c.setPlainText(formatted_all.strip())
            else:
                self.txt_c.setPlainText(clean_chessbase_annotations(self.current_position_comments.get(self.active_comment_lang, "")))
        finally:
            self.block_signals_details(False)
            
        self.update_symbol_buttons_style(new_eval)
        self.update_comment_lang_button_style()
        self.details_changed = True
        self.save_timer.start()
        self.refresh_candidate_moves_table()

    def insert_symbol(self, s):
        self.toggle_symbol(s)

    def on_details_changed(self):
        if not self._is_ui_valid(): return
        if getattr(self, '_loading_details', False): return
        
        tag_str = self.board_widget.get_chessbase_annotation_tags()
        from opening_fenix.core.utils import clean_chessbase_annotations, parse_pgn_tagged_comment, get_multilingual_comment_dict

        def attach_tags(val: str) -> str:
            clean = clean_chessbase_annotations(val)
            if tag_str and clean:
                return f"{tag_str} {clean}".strip()
            elif tag_str:
                return tag_str
            return clean

        if getattr(self, "dual_comment_mode", False):
            txt_src = self.txt_c.toPlainText().strip()
            txt_tgt = self.txt_c_dual.toPlainText().strip() if hasattr(self, 'txt_c_dual') else ""
            if txt_src or tag_str:
                self.current_position_comments[self.dual_source_lang] = attach_tags(txt_src)
            elif self.dual_source_lang in self.current_position_comments:
                del self.current_position_comments[self.dual_source_lang]

            if txt_tgt or tag_str:
                self.current_position_comments[self.dual_target_lang] = attach_tags(txt_tgt)
            elif self.dual_target_lang in self.current_position_comments:
                del self.current_position_comments[self.dual_target_lang]
        elif self.active_comment_lang == "all":
            txt = self.txt_c.toPlainText().strip()
            tagged = parse_pgn_tagged_comment(txt)
            if tagged:
                self.current_position_comments = {k: attach_tags(v) for k, v in tagged.items()}
            elif txt:
                self.current_position_comments = {k: attach_tags(v) for k, v in get_multilingual_comment_dict(txt, default_lang="de").items()}
            else:
                self.current_position_comments = {"de": tag_str} if tag_str else {}
        else:
            txt = self.txt_c.toPlainText().strip()
            if txt or tag_str:
                self.current_position_comments[self.active_comment_lang] = attach_tags(txt)
            elif self.active_comment_lang in self.current_position_comments:
                del self.current_position_comments[self.active_comment_lang]

        # Update current variation dictionary for active language
        edit_lang = self.dual_target_lang if getattr(self, "dual_comment_mode", False) else (self.active_comment_lang if self.active_comment_lang != "all" else "de")
        if not hasattr(self, 'current_position_variations') or not self.current_position_variations:
            self.current_position_variations = {1: {}, 2: {}, 3: {}}
        v_inputs = {1: self.i_v1, 2: self.i_v2, 3: self.i_v3}
        for idx, inp in v_inputs.items():
            if inp is not None and not sip.isdeleted(inp):
                txt_v = inp.text().strip()
                if txt_v:
                    self.current_position_variations[idx][edit_lang] = txt_v
                elif edit_lang in self.current_position_variations[idx]:
                    del self.current_position_variations[idx][edit_lang]
        
        self.update_symbol_buttons_style(self.get_current_position_eval_symbol())
        self.update_comment_lang_button_style()
        self.details_changed = True
        self.save_timer.start()

    def save_current_details_now(self):
        if self.save_timer.isActive(): self.save_timer.stop()
        if self.details_changed and self.backend.active_repo_name:
            tag_str = self.board_widget.get_chessbase_annotation_tags()
            from opening_fenix.core.utils import clean_chessbase_annotations, format_multilingual_comment
            if self.current_position_comments:
                for lang in list(self.current_position_comments.keys()):
                    clean = clean_chessbase_annotations(self.current_position_comments[lang])
                    if tag_str and clean:
                        self.current_position_comments[lang] = f"{tag_str} {clean}".strip()
                    elif tag_str:
                        self.current_position_comments[lang] = tag_str
                    else:
                        self.current_position_comments[lang] = clean
            elif tag_str:
                self.current_position_comments = {"de": tag_str}

            from opening_fenix.core.utils import format_multilingual_variation
            v1_str = format_multilingual_variation(self.current_position_variations.get(1, {})) if (hasattr(self, 'current_position_variations') and self.current_position_variations.get(1)) else (self.i_v1.text().strip() if self.i_v1 and not sip.isdeleted(self.i_v1) else "")
            v2_str = format_multilingual_variation(self.current_position_variations.get(2, {})) if (hasattr(self, 'current_position_variations') and self.current_position_variations.get(2)) else (self.i_v2.text().strip() if self.i_v2 and not sip.isdeleted(self.i_v2) else "")
            v3_str = format_multilingual_variation(self.current_position_variations.get(3, {})) if (hasattr(self, 'current_position_variations') and self.current_position_variations.get(3)) else (self.i_v3.text().strip() if self.i_v3 and not sip.isdeleted(self.i_v3) else "")

            full_comment = format_multilingual_comment(self.current_position_comments)
            target_lang = self.dual_target_lang if getattr(self, "dual_comment_mode", False) else self.active_comment_lang
            try:
                names_changed = self.backend.update_position_data(
                    self.board_widget.board.fen(), 
                    full_comment, 
                    v1_str, 
                    v2_str, 
                    v3_str, 
                    auto_review=self.overhaul_active,
                    target_lang=target_lang
                )
            except Exception as e:
                logger.error(f"Failed to save position details: {e}", exc_info=True)
                try:
                    if getattr(self.backend, 'session', None):
                        self.backend.session.rollback()
                except Exception:
                    pass
                return
            if names_changed:
                self.update_structure_tree()
            if self.overhaul_active:
                self.update_overhaul_progress()
            # If we are in the Kontrolle tab, we might want to refresh the variation dropdown too
            if hasattr(self, 'tabs') and hasattr(self, 'tab_kontrolle') and self.tabs.currentWidget() == self.tab_kontrolle:
                self.init_management_slots(preserve_current=True)
            self.details_changed = False

    def on_tree_click(self, it, col):
        if col == 5:
            mid = it.data(0, Qt.ItemDataRole.UserRole + 1)
            # Toggle in backend
            self.backend.toggle_move_active(mid)
            # Refresh everything to ensure descendant colors are updated
            self.update_ui_from_fen()
            return

        self.save_current_details_now()
        uci = it.data(0, Qt.ItemDataRole.UserRole)
        if not uci: return
        self.board_widget.board.push(chess.Move.from_uci(uci))
        self.board_widget.update()
        self.play_sound("move")
        self.update_ui_from_fen()

    def _build_nag_menu(self, parent_menu: QMenu, uci: str) -> QMenu:
        """Build the Annotation (NAG) submenu with localized hover tooltips."""
        nag_menu = parent_menu.addMenu(tr_ui("creator.menu_nag", "Annotation (NAG)"))
        nag_menu.setToolTipsVisible(True)
        nags = [
            (tr_ui("creator.nag_none", "Keine"), 0, tr_ui("creator.nag_none_tooltip", "Keine Annotation")),
            ("!", 1, tr_ui("creator.nag_good_tooltip", "Guter Zug")),
            ("?", 2, tr_ui("creator.nag_mistake_tooltip", "Fehler")),
            ("!!", 3, tr_ui("creator.nag_brilliant_tooltip", "Brillanter Zug")),
            ("??", 4, tr_ui("creator.nag_blunder_tooltip", "Grober Patzer")),
            ("!?", 5, tr_ui("creator.nag_interesting_tooltip", "Interessanter Zug")),
            ("?!", 6, tr_ui("creator.nag_dubious_tooltip", "Fragwürdiger Zug")),
        ]
        nag_actions = set()
        for label, val, tooltip in nags:
            a = QAction(label, nag_menu)
            a.setToolTip(tooltip)
            a.setStatusTip(tooltip)
            a.triggered.connect(lambda checked=False, v=val: self.set_nag_action(uci, v))
            nag_menu.addAction(a)
            nag_actions.add(a)

        def _show_nag_tooltip(action):
            if action is None:
                QToolTip.hideText()
                return
            tip = action.toolTip()
            if tip:
                rect = nag_menu.actionGeometry(action)
                pos = nag_menu.mapToGlobal(QPoint(rect.right() + 4, rect.top()))
                QToolTip.showText(pos, tip, nag_menu, rect)
            else:
                QToolTip.hideText()

        nag_menu.hovered.connect(_show_nag_tooltip)
        nag_menu.aboutToHide.connect(QToolTip.hideText)
        # Qt's causedStack forwards submenu hovered signals to parent_menu; keep the tip for NAG actions.
        parent_menu.hovered.connect(lambda act: QToolTip.hideText() if act not in nag_actions else None)
        return nag_menu

    def show_tree_context_menu(self, pos):
        it = self.tree_widget.itemAt(pos)
        
        menu = QMenu(self)

        # Always add Debug info at the top
        act_debug = QAction(tr_ui("creator.act_debug_info", "🛠 Debug: Stellungs-Info anzeigen"), self)
        act_debug.triggered.connect(self.show_debug_position_info)
        menu.addAction(act_debug)
        menu.addSeparator()

        if not it:
            menu.exec(self.tree_widget.mapToGlobal(pos))
            return
        
        uci = it.data(0, Qt.ItemDataRole.UserRole)
        mid = it.data(0, Qt.ItemDataRole.UserRole + 1)
        act_del = QAction(tr_ui("creator.act_delete", "Löschen"), self)
        act_del.triggered.connect(lambda: self.delete_move_action(uci))
        menu.addAction(act_del)
        
        if mid:
            act_active = QAction(tr_ui("creator.act_toggle_active", "Aktiv / Inaktiv umschalten"), self)
            act_active.triggered.connect(lambda: self.on_tree_click(it, 5))
            menu.addAction(act_active)

        menu.addSeparator()
        self._build_nag_menu(menu, uci)
        levels = self.backend.get_repertoire_levels()
        lvl_menu = menu.addMenu(tr_ui("creator.menu_set_level", "Setze Level"))
        for lvl in levels:
            a = QAction(lvl['name'], self)
            a.triggered.connect(lambda checked, l=lvl['order']: self.set_level_action(mid, l))
            lvl_menu.addAction(a)
            
        if mid:
            lvl_stark_menu = menu.addMenu(tr_ui("creator.menu_set_level_strong", "Setze Level stark"))
            for lvl in levels:
                a = QAction(lvl['name'], self)
                a.triggered.connect(lambda checked, l=lvl['order']: self.set_level_strong_action(mid, l))
                lvl_stark_menu.addAction(a)

        menu.exec(self.tree_widget.mapToGlobal(pos))

    def show_debug_position_info(self):
        fen = self.board_widget.board.fen()
        incoming = self.backend.get_incoming_moves(fen)
        
        # Fetch good_moves and depth from DB
        clean_fen = " ".join(fen.split(" ")[:4])
        
        if not self.backend.session:
            QMessageBox.warning(self, tr_ui("creator.dlg_debug_info_title", "Debug Info"), tr_ui("creator.dlg_debug_info_no_db", "Datenbank-Verbindung ist nicht aktiv. Bitte das Repertoire neu laden."))
            return

        pos_entry = self.backend.session.query(Position).filter_by(fen=clean_fen).first()

        title = tr_ui("creator.dlg_position_analysis_title", "Stellungs-Analyse (Debug)")
        msg = f"<b>Aktuelle FEN:</b><br><code style='background-color: #eee;'>{fen}</code><br><br>"
        
        if pos_entry:
            msg += f"<b>Engine Analyse (Abgespeichert):</b><br>"
            if pos_entry.analysis_depth:
                msg += f"• Tiefe: {pos_entry.analysis_depth}<br>"
            
            if pos_entry.good_moves:
                try:
                    gm_ucis = json.loads(pos_entry.good_moves)
                    board = chess.Board(fen)
                    gm_sans = []
                    for u in gm_ucis:
                        try:
                            gm_sans.append(board.san(chess.Move.from_uci(u)))
                        except Exception:
                            gm_sans.append(u)
                    msg += f"• Alternate Good Moves: <b style='color: green;'>{', '.join(gm_sans)}</b><br>"
                except Exception as e:
                    msg += f"• Fehler beim laden der Good Moves: {e}<br>"
            else:
                msg += "• Keine gespeicherten Good Moves vorhanden.<br>"
            msg += "<br>"
        
        # Check for Duplicate Positions
        unique_pos_ids = set(m['to_pos_id'] for m in incoming)
        if len(unique_pos_ids) > 1:
            msg += f"<b style='color: red;'>⚠️ WARNUNG: {len(unique_pos_ids)} verschiedene IDs für diese FEN gefunden!</b><br>"
            msg += f"IDs: {', '.join(map(str, unique_pos_ids))}<br>Das ist die Ursache für Kaskadierungsprobleme.<br><br>"

        msg += f"<b>Eingehende Pfade ({len(incoming)}):</b><br>"

        # Setup Dialog for buttons
        d = QDialog(self)
        d.setWindowTitle(title)
        layout = QVBoxLayout(d)
        
        if not incoming:
            msg += "<i>Keine (Startstellung oder isolierte Stellung)</i>"
        else:
            for m in incoming:
                if m['level']:
                    lvl_text = f"<b>L{m['level']}</b>"
                    if not m.get('is_active', True):
                        lvl_text += f" <span style='color: #7f8c8d;'>({tr_ui('creator.debug_path_inactive', 'inaktiv')})</span>"
                    elif not m.get('is_reachable', True):
                        lvl_text += f" <span style='color: #e67e22;'>({tr_ui('creator.debug_path_unreachable', 'nicht erreichbar / inaktiver Zweig')})</span>"
                else:
                    lvl_text = "<span style='color: red;'>Kein Repertoire</span>"
                msg += f"<hr>• Zug: <b>{m['san']}</b> ({m['uci']}) -> Level: {lvl_text}<br>"
                msg += f"  Von FEN: <small>{m['parent_fen']}</small><br>"
                
                if not m['level']:
                    btn_fix = QPushButton(tr_ui("creator.btn_add_move_to_repo", "Add '{move}' to repertoire", move=m['san']))
                    btn_fix.clicked.connect(lambda checked, mid=m['move_id']: self._on_manual_gap_fix(mid, d))
                    layout.addWidget(btn_fix)
        
        # DISPLAY CASCADE TRACE
        if self.backend._last_cascade_trace:
            msg += "<br><br><b style='color: blue;'>Letzte Kaskadierung (Abbruch-Trace):</b><br>"
            for step in self.backend._last_cascade_trace[-5:]:
                msg += f"<hr>Stopp bei Pos ID {step['pos_id']}: {step['reason']}<br>"
                msg += f"Details: {', '.join(step['details'])}<br>"

        text_edit = QTextEdit()
        text_edit.setReadOnly(True)
        text_edit.setHtml(msg)
        layout.insertWidget(0, QLabel(tr_ui("creator.lbl_position_details", "Details zu dieser Stellung:")))
        layout.insertWidget(1, text_edit)
        
        btn_close = QPushButton(tr_ui("creator.btn_close", "Schließen"))
        btn_close.clicked.connect(d.accept)
        layout.addWidget(btn_close)
        d.resize(600, 500)
        d.exec()

    def _on_manual_gap_fix(self, mid, dialog):
        self.backend.manually_fix_gap(mid)
        dialog.accept()
        self.update_ui_from_fen()
        QMessageBox.information(self, tr_ui("creator.dlg_success", "Erfolg"), tr_ui("creator.dlg_gap_fixed_msg", "Zug wurde hinzugefügt. Ändere nun das Level erneut, um die Kaskadierung zu triggern."))

    def delete_move_action(self, u):
        res = self.backend.scan_and_get_impact(u, self.board_widget.board.fen())
        if isinstance(res, (tuple, list)) and len(res) == 2:
            m, p = res
        else:
            m, p = [], []
        if QMessageBox.question(self, tr_ui("creator.dlg_delete_title", "Löschen"), tr_ui("creator.dlg_delete_confirm_msg", "Sicher? {moves} Züge und {positions} Positionen werden gelöscht.", moves=m, positions=p)) == QMessageBox.StandardButton.Yes:
            self.backend.delete_move(u, self.board_widget.board.fen())
            self.update_ui_from_fen()

    def set_nag_action(self, u, v):
        self.backend.set_nag(u, self.board_widget.board.fen(), v)
        self.update_ui_from_fen()

    def set_level_action(self, mid, l):
        self.backend.update_move_level(mid, l)
        self.update_ui_from_fen()

    def set_level_strong_action(self, mid, l):
        res = self.backend.get_strong_level_impact(mid)
        if isinstance(res, (tuple, list)) and len(res) == 2:
            count, variations = res
        else:
            count, variations = 0, []
        if count == 0:
            self.backend.update_move_level_strong(mid, l)
            self.update_ui_from_fen()
            return
            
        var_str = ", ".join(variations[:10])
        if len(variations) > 10:
            var_str += f", ..."
            
        msg = f"Achtung: Du wirst {count} Züge in den folgenden Varianten ändern:\n\n\"{var_str}\"\n\nFortfahren?"
        if QMessageBox.warning(self, tr_ui("creator.dlg_set_strong_level_title", "Starkes Level setzen"), msg, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self.backend.update_move_level_strong(mid, l)
            self.update_ui_from_fen()

    def set_engine_button_blocked(self, blocked, message=""):
        self.btn_engine_toggle.setEnabled(not blocked)
        if blocked:
            self.btn_engine_toggle.setText(tr_ui("creator.btn_engine_blocked", "🚫 Engine blockiert"))
            self.btn_engine_toggle.setToolTip(message)
            # Stop local engine if it was running
            if self.btn_engine_toggle.isChecked():
                self.btn_engine_toggle.setChecked(False)
            if self.engine_thread:
                self.engine_thread.release_engine()
        else:
            self.btn_engine_toggle.setText(tr_ui("creator.btn_engine_start", "▶ Analyse starten"))
            self.btn_engine_toggle.setToolTip("")
            self.repolish(self.btn_engine_toggle)

    def toggle_engine_click(self):
        if not hasattr(self, "btn_engine_toggle") or not self.btn_engine_toggle or not self.btn_engine_toggle.isEnabled():
            return
        self.btn_engine_toggle.setChecked(not self.btn_engine_toggle.isChecked())

    def _set_engine_source_ui(self, source=None, show_go_deeper: bool = False):
        if hasattr(self, "lbl_engine_source_badge") and self.lbl_engine_source_badge:
            if source == "lichess_cloud":
                self.lbl_engine_source_badge.setText(f"· {tr_ui('creator.engine_badge_cloud', 'Cloud')}")
                self.lbl_engine_source_badge.show()
            elif source == "local":
                self.lbl_engine_source_badge.setText(f"· {tr_ui('creator.engine_badge_cache', 'Cache')}")
                self.lbl_engine_source_badge.show()
            else:
                self.lbl_engine_source_badge.hide()
        if hasattr(self, "btn_engine_go_deeper") and self.btn_engine_go_deeper:
            self.btn_engine_go_deeper.setVisible(bool(show_go_deeper))

    def _on_engine_go_deeper_clicked(self):
        if not (hasattr(self, "btn_engine_toggle") and self.btn_engine_toggle.isChecked()):
            return
        fen = self.board_widget.board.fen()
        if fen:
            self._request_engine_analysis(fen, force_local=True, infinite=True)

    def _on_clear_engine_cache_clicked(self):
        try:
            self._get_engine_cache().clear_multipv_cache()
            from opening_fenix.core.services.cloud_eval_service import reset_cloud_eval_state
            reset_cloud_eval_state()
            if hasattr(self, "lbl_engine_meta_sub") and self.lbl_engine_meta_sub:
                self.lbl_engine_meta_sub.setText(tr_ui("creator.engine_cache_cleared", "Cache geleert"))
        except Exception as err:
            logger.debug(f"Failed to clear engine MultiPV cache: {err}")

    def _get_current_engine_id(self):
        thread = getattr(self, "engine_thread", None)
        if thread is not None:
            eid = getattr(thread, "engine_id", None)
            if isinstance(eid, str) and eid.strip():
                return eid.strip()
            epath = getattr(thread, "engine_path", None)
            if isinstance(epath, str) and epath.strip():
                from opening_fenix.core.engine import resolve_engine_identifier
                return resolve_engine_identifier(epath)
        cfg = getattr(self, "config", None)
        if isinstance(cfg, dict):
            epath = cfg.get("engine_path")
            if isinstance(epath, str) and epath.strip():
                from opening_fenix.core.engine import resolve_engine_identifier
                return resolve_engine_identifier(epath)
        return None

    def _request_engine_analysis(self, fen: str, force_local: bool = False, infinite: bool = False):
        if not fen or not hasattr(self, "btn_engine_toggle") or not self.btn_engine_toggle.isChecked():
            return
        if not self.engine_thread:
            return

        req_id = getattr(self, "_engine_cloud_req_id", 0) + 1
        self._engine_cloud_req_id = req_id
        self._engine_active_fen = fen
        self._engine_is_infinite = bool(infinite)
        self._engine_placeholder_depth = 0
        self._engine_placeholder_pv_count = 0
        self._engine_live_depth = 0
        self._engine_showing_cached_source = None

        try:
            target_depth = int(self.combo_depth.currentText())
            requested_mpv = int(self.combo_lines.currentText())
        except (ValueError, TypeError):
            target_depth = 20
            requested_mpv = 3

        try:
            legal_count = chess.Board(fen).legal_moves.count()
        except Exception:
            legal_count = 0

        if legal_count == 0:
            self._set_engine_source_ui(None, show_go_deeper=False)
            self.engine_thread.set_position(fen)
            return

        needed_pv = max(1, min(requested_mpv, legal_count))
        use_cache = bool(self.config.get("engine_use_cache", True))
        use_cloud = bool(self.config.get("engine_use_cloud_eval", True))

        if force_local or infinite:
            self._set_engine_source_ui(None, show_go_deeper=False)
            if infinite and hasattr(self, "lbl_engine_meta_sub") and self.lbl_engine_meta_sub:
                if not (hasattr(self, "lbl_engine_big_score") and self.lbl_engine_big_score.isVisible()):
                    self.lbl_engine_meta_sub.setText(tr_ui("creator.engine_status_running", "Analysiert..."))
            self.engine_thread.set_position(fen, force_restart=True, infinite=bool(infinite))
            return

        # Tier 1: Local persistent MultiPV cache
        if use_cache:
            cached = self._get_engine_cache().get_multipv(fen)
            if cached:
                from opening_fenix.core.services.cloud_eval_service import (
                    CLOUD_EVAL_DEPTH_BUFFER,
                    format_cached_multipv_for_ui,
                    is_cloud_eval_expired,
                )
                src = cached.get("source") or "local"
                cache_valid = True
                if src == "lichess_cloud":
                    if is_cloud_eval_expired(cached.get("updated_at")):
                        cache_valid = False
                else:
                    current_engine_id = self._get_current_engine_id()
                    if current_engine_id and cached.get("engine") != current_engine_id:
                        cache_valid = False

                if cache_valid:
                    formatted = format_cached_multipv_for_ui(fen, cached, requested_mpv)
                    if formatted:
                        required_depth = target_depth + CLOUD_EVAL_DEPTH_BUFFER if src == "lichess_cloud" else target_depth
                        if cached.get("depth", 0) >= required_depth and cached.get("multipv_count", 0) >= needed_pv:
                            self._engine_showing_cached_source = src
                            self._render_engine_lines(formatted)
                            self._set_engine_source_ui(src, show_go_deeper=True)
                            if hasattr(self.engine_thread, "clear_position"):
                                self.engine_thread.clear_position()
                            return
                        if src != "lichess_cloud":
                            self._render_engine_lines(formatted)
                            self._engine_placeholder_depth = int(cached.get("depth", 0))
                            self._engine_placeholder_pv_count = len(formatted)
                            self._engine_showing_cached_source = src
                            self._set_engine_source_ui(src, show_go_deeper=False)

        # Tier 2: Lichess Cloud Eval API (async, runs in parallel with local Stockfish)
        if use_cloud:
            token = self.config.get("lichess_token")
            self._get_cloud_eval_worker().request(fen, needed_pv, req_id, token)

        # Tier 3: Local Stockfish (starts immediately without waiting for Lichess)
        if self._engine_placeholder_depth == 0:
            self._set_engine_source_ui(None, show_go_deeper=False)
        self.engine_thread.set_position(fen, force_restart=True, infinite=False)

    def _on_cloud_eval_ready(self, fen: str, request_id: int, result):
        if request_id != getattr(self, "_engine_cloud_req_id", 0):
            return
        if fen != getattr(self, "_engine_active_fen", None):
            return
        if not (hasattr(self, "btn_engine_toggle") and self.btn_engine_toggle.isChecked()):
            return
        if getattr(self, "_engine_is_infinite", False):
            return
        if self._is_board_dragging():
            self._deferred_cloud_eval = (fen, request_id, result)
            return

        try:
            target_depth = int(self.combo_depth.currentText())
            requested_mpv = int(self.combo_lines.currentText())
        except (ValueError, TypeError):
            target_depth = 20
            requested_mpv = 3

        try:
            legal_count = chess.Board(fen).legal_moves.count()
        except Exception:
            legal_count = 1
        needed_pv = max(1, min(requested_mpv, max(1, legal_count)))

        if result and isinstance(result, dict):
            from opening_fenix.core.services.cloud_eval_service import (
                CLOUD_EVAL_DEPTH_BUFFER,
                cached_lines_to_engine_infos,
                format_cached_multipv_for_ui,
            )
            required_cloud_depth = target_depth + CLOUD_EVAL_DEPTH_BUFFER
            is_sufficient = (
                result.get("depth", 0) >= required_cloud_depth
                and result.get("multipv_count", 0) >= needed_pv
            )
            if not is_sufficient:
                return

            try:
                self._get_engine_cache().set_multipv(
                    fen,
                    result["depth"],
                    result["lines"],
                    source="lichess_cloud",
                    knodes=result.get("knodes"),
                )
            except Exception as err:
                logger.debug(f"Failed to cache cloud eval: {err}")

            if self.backend:
                try:
                    infos = cached_lines_to_engine_infos(fen, result)
                    if infos:
                        is_exh = self.backend.handle_engine_analysis_finished(fen, result["depth"], infos)
                        if is_exh and hasattr(self, "refresh_candidate_moves_table"):
                            self.refresh_candidate_moves_table()
                except Exception as err:
                    logger.debug(f"Failed to apply cloud eval to backend: {err}")

            formatted = format_cached_multipv_for_ui(fen, result, requested_mpv)
            if formatted:
                if getattr(self, "_engine_live_depth", 0) >= int(result.get("depth", 0)):
                    return
                if self.engine_thread and hasattr(self.engine_thread, "clear_position"):
                    self.engine_thread.clear_position()
                self._engine_placeholder_depth = 0
                self._engine_placeholder_pv_count = 0
                self._engine_showing_cached_source = "lichess_cloud"
                self._render_engine_lines(formatted)
                self._set_engine_source_ui("lichess_cloud", show_go_deeper=True)
                return

    def on_engine_cache_snapshot(self, fen: str, depth: int, lines: list):
        if not fen or not depth or not lines:
            return
        try:
            from opening_fenix.core.services.cloud_eval_service import engine_infos_to_cached_lines
            cached_lines = engine_infos_to_cached_lines(lines)
            if cached_lines:
                self._get_engine_cache().set_multipv(
                    fen,
                    depth,
                    cached_lines,
                    source="local",
                    engine_id=self._get_current_engine_id(),
                )
        except Exception as err:
            logger.debug(f"Failed to save engine cache snapshot: {err}")

    def _clear_engine_table_for_idle(self):
        """Clears the engine analysis table and resets the panel to its initial idle appearance."""
        if hasattr(self, "table_engine") and self.table_engine is not None:
            self.table_engine.setRowCount(0)
        self._engine_displayed_fen = None
        self._deferred_engine_output = None
        if hasattr(self, "_set_engine_source_ui"):
            self._set_engine_source_ui(None, show_go_deeper=False)
        if hasattr(self, "lbl_engine_big_score") and self.lbl_engine_big_score:
            self.lbl_engine_big_score.hide()
            self.lbl_engine_big_score.setText("")
        if hasattr(self, "lbl_engine_meta_sub") and self.lbl_engine_meta_sub:
            self.lbl_engine_meta_sub.setText(tr_ui("creator.engine_status_idle", "Lokale Engine"))
        if hasattr(self, "engine_eval_bar") and self.engine_eval_bar:
            self.engine_eval_bar.reset()

    def _on_engine_toggle_toggled(self, checked):
        if checked:
            txt = tr_ui("creator.btn_engine_stop", "⏹ Analyse stoppen")
            self.btn_engine_toggle.setText(txt)
            self.btn_engine_toggle.setToolTip(txt)
            if hasattr(self, 'lbl_engine_meta_sub') and self.lbl_engine_meta_sub:
                self.lbl_engine_meta_sub.setText(tr_ui("creator.engine_status_running", "Analysiert..."))
        else:
            if (
                getattr(self, "_engine_displayed_fen", None) is None
                and hasattr(self, "table_engine")
                and self.table_engine is not None
                and self.table_engine.rowCount() > 0
                and getattr(self, "board_widget", None)
                and getattr(self.board_widget, "board", None)
            ):
                self._engine_displayed_fen = " ".join(self.board_widget.board.fen().strip().split()[:4])
            self._engine_cloud_req_id = getattr(self, "_engine_cloud_req_id", 0) + 1
            self._engine_placeholder_depth = 0
            self._engine_placeholder_pv_count = 0
            self._engine_live_depth = 0
            self._engine_is_infinite = False
            self._engine_showing_cached_source = None
            self._set_engine_source_ui(None, show_go_deeper=False)
            txt = tr_ui("creator.btn_engine_start", "▶ Analyse starten")
            self.btn_engine_toggle.setText(txt)
            self.btn_engine_toggle.setToolTip(txt)
            if hasattr(self, 'lbl_engine_big_score') and self.lbl_engine_big_score:
                self.lbl_engine_big_score.hide()
                self.lbl_engine_big_score.setText("")
            if hasattr(self, 'lbl_engine_meta_sub') and self.lbl_engine_meta_sub:
                self.lbl_engine_meta_sub.setText(tr_ui("creator.engine_status_idle", "Lokale Engine"))
            if hasattr(self, 'engine_eval_bar') and self.engine_eval_bar:
                self.engine_eval_bar.reset()
        self.btn_engine_toggle.update()
        self.toggle_engine(checked)

    def _on_engine_setting_changed(self):
        if not hasattr(self, 'combo_lines') or not hasattr(self, 'combo_depth') or not hasattr(self, 'combo_threads') or not hasattr(self, 'combo_hash'):
            return
        try:
            lines = int(self.combo_lines.currentText())
            depth = int(self.combo_depth.currentText())
            threads = int(self.combo_threads.currentText())
            if self.sender() == self.combo_hash:
                self.config["engine_hash"] = str(self.combo_hash.currentText())
            hash_val = resolve_engine_hash(self.config.get("engine_hash"))
        except (ValueError, TypeError):
            return

        self.config["engine_multipv"] = str(lines)
        self.config["engine_depth"] = str(depth)
        self.config["engine_threads"] = str(threads)
        if hasattr(self, "chk_engine_use_cache") and self.chk_engine_use_cache is not None:
            self.config["engine_use_cache"] = bool(self.chk_engine_use_cache.isChecked())
        if hasattr(self, "chk_engine_cloud_eval") and self.chk_engine_cloud_eval is not None:
            self.config["engine_use_cloud_eval"] = bool(self.chk_engine_cloud_eval.isChecked())
        self.save_config()

        if self.engine_thread and self.engine_thread.isRunning():
            self.engine_thread.update_config(
                threads=threads,
                depth=depth,
                use_depth_limit=True,
                multipv=lines,
                hash_size=hash_val
            )
            if hasattr(self, "btn_engine_toggle") and self.btn_engine_toggle.isChecked():
                fen = self.board_widget.board.fen()
                if fen:
                    self._request_engine_analysis(fen)

    def toggle_engine(self, active):
        if active and (not self.engine_thread or not self.engine_thread.isRunning()):
            self.init_engine()
            
        if self.engine_thread:
            # SAVE SETTINGS TO CONFIG
            self.config["engine_threads"] = self.combo_threads.currentText()
            self.config["engine_depth"] = self.combo_depth.currentText()
            self.config["engine_multipv"] = self.combo_lines.currentText()
            self.save_config()

            hash_val = resolve_engine_hash(self.config.get("engine_hash"))
            self.engine_thread.update_config(
                int(self.combo_threads.currentText()), 
                int(self.combo_depth.currentText()), 
                True, 
                int(self.combo_lines.currentText()),
                hash_size=hash_val
            )
            self.engine_thread.toggle_analysis(active)
            if active: 
                self.table_engine.setRowCount(0)
                self._request_engine_analysis(self.board_widget.board.fen())
        elif active:
            from opening_fenix.gui.dialogs.engine_setup_dialog import prompt_engine_if_missing
            ep = prompt_engine_if_missing(self, self.config)
            if ep:
                self.config["engine_path"] = ep
                self.init_engine()
                if self.engine_thread:
                    self.toggle_engine(True)
                    return

            # Reset button UI state if setup was cancelled or failed
            self.btn_engine_toggle.blockSignals(True)
            self.btn_engine_toggle.setChecked(False)
            self._on_engine_toggle_toggled(False)
            self.btn_engine_toggle.blockSignals(False)

    def _render_engine_lines(self, d):
        src_fen = getattr(self, "_engine_active_fen", None)
        if not src_fen and getattr(self, "board_widget", None) and getattr(self.board_widget, "board", None):
            src_fen = self.board_widget.board.fen()
        self._engine_displayed_fen = " ".join(src_fen.strip().split()[:4]) if src_fen else None

        self.table_engine.setUpdatesEnabled(False)
        try:
            target_count = len(d)
            if self.table_engine.rowCount() != target_count:
                self.table_engine.setRowCount(target_count)

            for r, l in enumerate(d):
                # Column 0: Score
                it0 = self.table_engine.item(r, 0)
                if not it0:
                    it0 = QTableWidgetItem()
                    self.table_engine.setItem(r, 0, it0)
                it0.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                it0.setText(l.get('score', '...'))

                # Column 1: Depth
                it1 = self.table_engine.item(r, 1)
                if not it1:
                    it1 = QTableWidgetItem()
                    self.table_engine.setItem(r, 1, it1)
                it1.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                it1.setText(str(l.get('depth', '')))

                # Column 2: Move / PV
                it2 = self.table_engine.item(r, 2)
                if not it2:
                    it2 = QTableWidgetItem()
                    self.table_engine.setItem(r, 2, it2)
                it2.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                pv_text = l.get('pv', '')
                it2.setText(pv_text)
                it2.setToolTip(pv_text)
                it2.setData(Qt.ItemDataRole.UserRole, l.get('first_uci') or None)
        finally:
            self.table_engine.setUpdatesEnabled(True)
        if hasattr(self, 'engine_eval_bar') and self.engine_eval_bar and isinstance(d[0], dict):
            top_score = str(d[0].get('score', ''))
            top_depth = str(d[0].get('depth', ''))
            self.engine_eval_bar.set_evaluation(top_score, top_depth)
            if hasattr(self, 'lbl_engine_big_score') and self.lbl_engine_big_score:
                if top_score:
                    self.lbl_engine_big_score.setText(top_score)
                    self.lbl_engine_big_score.show()
                else:
                    self.lbl_engine_big_score.hide()
            if hasattr(self, 'lbl_engine_meta_sub') and self.lbl_engine_meta_sub and top_depth:
                self.lbl_engine_meta_sub.setText(
                    tr_ui("creator.engine_depth_badge", "Tiefe {depth}", depth=top_depth)
                )

    def update_engine_output(self, d):
        if not d:
            return
        if self._is_board_dragging():
            self._deferred_engine_output = d
            return
        if (
            getattr(self, "_engine_showing_cached_source", None) is not None
            and getattr(self, "_engine_placeholder_depth", 0) == 0
            and not getattr(self, "_engine_is_infinite", False)
        ):
            return
        if isinstance(d[0], str):
            if getattr(self, "_engine_placeholder_depth", 0) > 0:
                return
            if hasattr(self, 'engine_eval_bar') and self.engine_eval_bar:
                self.engine_eval_bar.reset()
            if hasattr(self, 'lbl_engine_big_score') and self.lbl_engine_big_score:
                self.lbl_engine_big_score.hide()
            self.table_engine.setUpdatesEnabled(False)
            try:
                self.table_engine.setRowCount(1)
                it0 = QTableWidgetItem("")
                it0.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                it1 = QTableWidgetItem("")
                it1.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                status_item = QTableWidgetItem(d[0])
                status_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table_engine.setItem(0, 0, it0)
                self.table_engine.setItem(0, 1, it1)
                self.table_engine.setItem(0, 2, status_item)
            finally:
                self.table_engine.setUpdatesEnabled(True)
            return

        placeholder_depth = getattr(self, "_engine_placeholder_depth", 0)
        if placeholder_depth > 0 and not getattr(self, "_engine_is_infinite", False):
            try:
                live_depth = int(d[0].get("depth") or 0)
            except (TypeError, ValueError):
                live_depth = 0
            placeholder_pv = getattr(self, "_engine_placeholder_pv_count", 0)
            if live_depth < placeholder_depth and not (
                len(d) > placeholder_pv and live_depth >= min(12, placeholder_depth)
            ):
                return
            self._engine_placeholder_depth = 0
            self._engine_placeholder_pv_count = 0
            self._engine_showing_cached_source = None
            self._set_engine_source_ui(None, show_go_deeper=False)

        try:
            self._engine_live_depth = int(d[0].get("depth") or 0)
        except (TypeError, ValueError):
            self._engine_live_depth = 0
        self._render_engine_lines(d)

    def on_db_update(self, f, d, e):
        if getattr(self, '_pending_db_eval', None) is not None and self._pending_db_eval[0] != f:
            self._flush_pending_db_eval()
        self._pending_db_eval = (f, d, e)
        if hasattr(self, '_db_eval_flush_timer') and self._db_eval_flush_timer:
            if not self._db_eval_flush_timer.isActive():
                self._db_eval_flush_timer.start()

    def _flush_pending_db_eval(self):
        if hasattr(self, '_db_eval_flush_timer') and self._db_eval_flush_timer:
            try:
                self._db_eval_flush_timer.stop()
            except Exception:
                pass
        pending = getattr(self, '_pending_db_eval', None)
        self._pending_db_eval = None
        if pending and self.backend and getattr(self.backend, 'session', None):
            f, d, e = pending
            try:
                self.backend.update_position_analysis(f, d, e)
            except Exception as err:
                logger.debug(f"Deferred DB eval flush failed: {err}")

    def on_engine_analysis_finished(self, fen, depth, lines):
        if not self.backend:
            return
        if self._is_board_dragging():
            self._deferred_engine_finished = (fen, depth, lines)
            return
        if getattr(self, '_pending_db_eval', None) and self._pending_db_eval[0] == fen:
            self._pending_db_eval = None
            if hasattr(self, '_db_eval_flush_timer') and self._db_eval_flush_timer:
                self._db_eval_flush_timer.stop()
        is_exhaustive = self.backend.handle_engine_analysis_finished(fen, depth, lines)
        if is_exhaustive and hasattr(self, 'refresh_candidate_moves_table'):
            self.refresh_candidate_moves_table()
        if (
            fen == getattr(self, "_engine_active_fen", None)
            and not getattr(self, "_engine_is_infinite", False)
            and hasattr(self, "btn_engine_toggle")
            and self.btn_engine_toggle.isChecked()
        ):
            self._set_engine_source_ui(None, show_go_deeper=True)

    def _prewarm_repo_settings_dialog(self):
        from PyQt6 import sip
        if sip.isdeleted(self):
            return
        if not hasattr(self, 'repo_settings_dialog') or not self.repo_settings_dialog or sip.isdeleted(self.repo_settings_dialog):
            try:
                self.repo_settings_dialog = RepoSettingsDialog(self, self.backend)
                self.repo_settings_dialog.finished.connect(self._on_settings_closed)
            except Exception as e:
                logger.debug(f"Repo settings prewarm deferred: {e}")

    def open_repo_settings(self):
        from PyQt6 import sip
        active_repo = getattr(self, 'active_repo_name', None) or getattr(self.backend, 'active_repo_name', None)
        if active_repo and getattr(self.backend, 'active_repo_name', None) != active_repo:
            try:
                self.backend.load_repertoire(active_repo, self.is_test)
            except DatabaseCorruptedException as e:
                logger.error(f"CreatorWindow: Failed to load corrupted repertoire '{active_repo}': {e}")
                QMessageBox.critical(
                    self,
                    tr_ui("main.dlg_db_defective_title", "Database corrupted"),
                    tr_ui(
                        "creator.msg_repo_corrupted_load",
                        "The repertoire '{name}' is corrupted and cannot be loaded.\n\nError: {error}",
                        name=active_repo,
                        error=e,
                    ),
                )
                return

        if not hasattr(self, 'repo_settings_dialog') or not self.repo_settings_dialog or sip.isdeleted(self.repo_settings_dialog):
            self.repo_settings_dialog = RepoSettingsDialog(self, self.backend)
            self.repo_settings_dialog.finished.connect(self._on_settings_closed)
        else:
            self.repo_settings_dialog.backend = self.backend
            if hasattr(self.repo_settings_dialog, 'on_reopen'):
                self.repo_settings_dialog.on_reopen()

        if hasattr(self.repo_settings_dialog, 'select_course') and active_repo:
            self.repo_settings_dialog.select_course(active_repo)
        
        bring_window_to_front(self.repo_settings_dialog)

