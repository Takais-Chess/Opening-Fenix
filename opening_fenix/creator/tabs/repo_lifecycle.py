import sys
import os
import json
from typing import List
from PyQt6 import sip
import chess
import chess.engine
import chess.pgn
import webbrowser

from PyQt6.QtWidgets import (
    QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QFileDialog, QMessageBox, QComboBox, QInputDialog, QCheckBox, QFormLayout,
    QDialog, QProgressDialog, QApplication
)
from PyQt6.QtCore import Qt, QTimer, QUrl, QEvent
from PyQt6.QtGui import QIcon, QColor
from PyQt6.QtMultimedia import QSoundEffect

from opening_fenix.core.db.database import DatabaseCorruptedException
from opening_fenix.core.data_tools import get_base_path
from opening_fenix.core.utils import get_repertoire_db_path, volume_percent_to_gain, resolve_engine_hash
from opening_fenix.core.threads import PGNImportThread

from opening_fenix.core.services.lichess_lockout_service import LichessLockoutWorker
from opening_fenix.core.logger import logger
from opening_fenix.creator.repo_selection_dialog import NewRepertoireDialog

# Import centralized styles
from opening_fenix.gui.styles import COLORS, set_consistent_icon, get_bw_glass_style, get_chevron_icon_path, get_tooltip_style
from opening_fenix.gui.scaling import scale
from opening_fenix.core.translation import tr_ui




def _cw_mod():
    import opening_fenix.creator.creator_window as _cw
    return _cw


class RepoLifecycleMixin:
    def _on_settings_closed(self):
        # Restore backend to creator's active repo if settings dialog switched it
        active_repo = getattr(self, 'active_repo_name', None)
        if active_repo and getattr(self.backend, 'active_repo_name', None) != active_repo:
            db_path = get_repertoire_db_path(active_repo, self.is_test)
            if db_path and os.path.exists(db_path):
                try:
                    self.backend.load_repertoire(active_repo, self.is_test)
                    if hasattr(self, 'hole_thread') and self.hole_thread and getattr(self.hole_thread, 'repo_name', None) != active_repo:
                        self.clear_search_tab()
                except DatabaseCorruptedException as e:
                    logger.error(f"CreatorWindow: Failed to reload corrupted repertoire '{active_repo}': {e}")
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
                    self.load_repertoire(None)
                    return
            else:
                from opening_fenix.core.services.repertoire_service import RepertoireService
                remaining = RepertoireService().get_all_repertoires()
                if remaining:
                    self.load_repertoire(remaining[0])
                else:
                    self.load_repertoire(None)

        # Ensure latest repertoire settings (e.g. elo category) are applied to CreatorWindow
        if hasattr(self, 'backend') and self.backend and getattr(self.backend, 'session', None):
            try:
                self.backend.session.expire_all()
            except Exception:
                pass
            self._load_saved_elo_or_autoselect()

        # Invalidate in-memory levels and transposition caches, and refresh slots across all search tabs
        from opening_fenix.core.services.repertoire_core_service import invalidate_repertoire_levels_cache
        if hasattr(self, 'backend') and self.backend:
            invalidate_repertoire_levels_cache(getattr(self.backend, 'active_repo_name', None))
            self.backend.clear_cache()
        self.clear_transposition_caches()
        self.init_management_slots(preserve_current=True)
        self.update_structure_tree()
        if hasattr(self, "tabs") and hasattr(self, "tab_transpositions") and self.tabs.currentWidget() == self.tab_transpositions:
            self.update_transpositions_tab()
        elif hasattr(self, "tabs") and hasattr(self, "tab_kontrolle") and self.tabs.currentWidget() == self.tab_kontrolle:
            self.update_overhaul_progress()

        # Update the load button cover image in case cover was added or removed
        self.refresh_active_repo_cover()

        # Reload engine settings from config.json and apply changes to live engine/combos
        old_ep = self.config.get("engine_path", "")
        old_hash = resolve_engine_hash(self.config.get("engine_hash"))
        old_threads = str(self.config.get("engine_threads", ""))

        cp = os.path.join(_cw_mod().get_user_dir(), "config.json")
        if os.path.exists(cp):
            try:
                with open(cp, "r", encoding="utf-8") as f:
                    disk_cfg = json.load(f)
                if isinstance(disk_cfg, dict):
                    for k in ("engine_path", "engine_hash", "engine_threads"):
                        if k in disk_cfg:
                            self.config[k] = disk_cfg[k]
            except Exception:
                pass

        new_ep = self.config.get("engine_path", "")
        new_hash = resolve_engine_hash(self.config.get("engine_hash"))
        new_hash_str = str(new_hash)
        new_threads = str(self.config.get("engine_threads", ""))

        if hasattr(self, "combo_hash") and self.combo_hash:
            if self.combo_hash.findText(new_hash_str) != -1 and self.combo_hash.currentText() != new_hash_str:
                self.combo_hash.blockSignals(True)
                self.combo_hash.setCurrentText(new_hash_str)
                self.combo_hash.blockSignals(False)

        if hasattr(self, "combo_threads") and self.combo_threads and new_threads:
            if self.combo_threads.findText(new_threads) != -1 and self.combo_threads.currentText() != new_threads:
                self.combo_threads.blockSignals(True)
                self.combo_threads.setCurrentText(new_threads)
                self.combo_threads.blockSignals(False)

        if self.engine_thread and self.engine_thread.isRunning():
            if new_ep != old_ep:
                was_active = bool(hasattr(self, "btn_engine_toggle") and self.btn_engine_toggle.isChecked())
                try:
                    self.engine_thread.stop_engine()
                    self.engine_thread.wait(1000)
                except Exception:
                    pass
                self.engine_thread = None
                if was_active:
                    self.toggle_engine(True)
            elif new_hash != old_hash or new_threads != old_threads:
                try:
                    t_val = int(self.combo_threads.currentText()) if hasattr(self, "combo_threads") else int(new_threads or 4)
                    d_val = int(self.combo_depth.currentText()) if hasattr(self, "combo_depth") else 20
                    l_val = int(self.combo_lines.currentText()) if hasattr(self, "combo_lines") else 3
                    h_val = new_hash
                    self.engine_thread.update_config(
                        threads=t_val,
                        depth=d_val,
                        use_depth_limit=True,
                        multipv=l_val,
                        hash_size=h_val,
                    )
                except Exception:
                    pass

        # Re-check lockout status after closing settings in case settings were changed
        QTimer.singleShot(500, self.trigger_lichess_lockout_check)
        try:
            from opening_fenix.core.services.cloud_sync_manager import CloudSyncManager
            CloudSyncManager.instance().refresh_status()
        except Exception:
            pass

    def open_storage_settings(self):
        self.open_repo_settings()
        if hasattr(self, 'repo_settings_dialog') and self.repo_settings_dialog and hasattr(self.repo_settings_dialog, 'navigate_to_storage'):
            self.repo_settings_dialog.navigate_to_storage()

    def refresh_active_repo_cover(self):
        """Refreshes the active repertoire load button cover thumbnail."""
        if hasattr(self, 'btn_load_repo') and self.btn_load_repo:
            repo_name = getattr(self.backend, 'active_repo_name', None) if hasattr(self, 'backend') and self.backend else None
            self.btn_load_repo.update_repo(repo_name)



    def open_settings_from_lockout(self):
        """Emergency bypass: hides the overlay and opens settings for the user to disable."""
        if hasattr(self, 'lockout_overlay') and self.lockout_overlay:
            self.lockout_overlay.unlock()
        self.open_repo_settings()
        if hasattr(self, 'repo_settings_dialog') and self.repo_settings_dialog:
            self.repo_settings_dialog.sidebar.setCurrentRow(0)

    def trigger_lichess_lockout_check(self, manual=False):
        """Asynchronously checks if any monitored Lichess user is currently playing."""
        if hasattr(self, 'lockout_worker') and self.lockout_worker and self.lockout_worker.isRunning():
            return

        # Reload latest config from disk safely
        cp = os.path.join(_cw_mod().get_user_dir(), "config.json")
        if os.path.exists(cp):
            try:
                with open(cp, "r", encoding="utf-8") as f:
                    disk_cfg = json.load(f)
                    if isinstance(disk_cfg, dict):
                        # Preserve in-memory active tabs if dirty or unpersisted
                        if "creator_active_tabs" in self.config and "creator_active_tabs" not in disk_cfg:
                            disk_cfg["creator_active_tabs"] = self.config["creator_active_tabs"]
                        self.config.update(disk_cfg)
            except Exception:
                pass

        if not self.config.get("lichess_lockout_enabled", False):
            if hasattr(self, 'lockout_overlay') and self.lockout_overlay:
                self.lockout_overlay.unlock()
                if manual:
                    self.lockout_overlay.set_checking_state(False)
            return

        self.lockout_worker = LichessLockoutWorker(self.config, parent=self)
        self.lockout_worker.check_completed.connect(
            lambda is_playing, users, gids, msg: self._on_lockout_check_completed(is_playing, users, gids, msg, manual)
        )
        self.lockout_worker.check_failed.connect(
            lambda err: self._on_lockout_check_failed(err, manual)
        )
        self.lockout_worker.start()

    def _on_lockout_check_completed(self, is_playing: bool, playing_users: list, game_ids: dict, msg: str, manual: bool):
        if hasattr(self, 'lockout_overlay') and self.lockout_overlay:
            self.lockout_overlay.set_checking_state(False)
            if is_playing:
                self.lockout_overlay.show_lockout(playing_users, game_ids)
                if manual:
                    self.lockout_overlay.show_feedback(
                        tr_ui("lockout.still_playing", "⚠️ Partie läuft noch! Creator bleibt gesperrt."), 
                        is_error=True
                    )
            else:
                self.lockout_overlay.unlock()

    def _on_lockout_check_failed(self, error_message: str, manual: bool):
        if hasattr(self, 'lockout_overlay') and self.lockout_overlay:
            self.lockout_overlay.set_checking_state(False)
            if manual:
                self.lockout_overlay.show_feedback(
                    tr_ui("lockout.network_error", "Fehler bei Lichess-Verbindung: {err}", err=error_message),
                    is_error=True
                )

    def delete_repertoire_action(self, repo_name=None):
        """Actual deletion of the active repertoire files and notifying windows."""
        if repo_name is None:
            repo_name = getattr(self.backend, "active_repo_name", None) or getattr(self, "active_repo_name", None)
        if not repo_name:
            return False, "Kein Repertoire angegeben."
            
        was_active = (
            getattr(self.backend, "active_repo_name", None) == repo_name or 
            getattr(self, "active_repo_name", None) == repo_name
        )
        if was_active:
            # Stop any running debounce timers
            if hasattr(self, "save_timer") and self.save_timer:
                self.save_timer.stop()
            self.details_changed = False

            # Stop active background threads immediately
            for thread_attr in [
                "hole_thread", "global_transpos_thread", "_fen_index_thread",
                "_bfs_thread", "_path_quality_thread", "_instant_multipv_thread"
            ]:
                if hasattr(self, thread_attr):
                    th = getattr(self, thread_attr)
                    if th:
                        try:
                            if hasattr(th, "stop"):
                                th.stop()
                            if hasattr(th, "requestInterruption"):
                                th.requestInterruption()
                            th.wait(2000)
                        except Exception:
                            pass
                        try:
                            setattr(self, thread_attr, None)
                        except Exception:
                            pass

            self.backend.close()
            self.backend.active_repo_name = None
            self.active_repo_name = None

        from opening_fenix.core.data_tools import delete_repertoire_db
        success, msg = delete_repertoire_db(repo_name)
        
        if success:
            # Notify application widgets
            from opening_fenix.core.services.repertoire_service import RepertoireService
            for w in QApplication.topLevelWidgets():
                if hasattr(w, "on_repertoire_deleted"):
                    try: w.on_repertoire_deleted()
                    except Exception: pass
                if hasattr(w, "change_repertoire"):
                    try:
                        if getattr(getattr(w, "repertoire_manager", None), "active_repertoire_name", None) == repo_name:
                            w.repertoire_manager.core.active_repertoire_name = None
                            if hasattr(w, "sorted_repo_names") and w.sorted_repo_names and repo_name in w.sorted_repo_names:
                                w.sorted_repo_names.remove(repo_name)
                            next_repo = w.sorted_repo_names[0] if getattr(w, "sorted_repo_names", None) else None
                            w.change_repertoire(next_repo)
                        w.refresh_repertoire_buttons()
                    except Exception: pass
            
            # If the creator window had this repertoire loaded, switch to remaining or clear
            if was_active:
                remaining = RepertoireService().get_all_repertoires()
                if remaining:
                    self.load_repertoire(remaining[0])
                else:
                    self.load_repertoire(None)
            return True, msg
        else:
            if was_active:
                # Restore active_repo_name if deletion failed
                self.active_repo_name = repo_name
                try:
                    self.backend.load_repertoire(repo_name, self.is_test)
                except Exception:
                    pass
            QMessageBox.critical(
                self,
                tr_ui("creator.dlg_delete_error_title", "Error deleting"),
                tr_ui(
                    "creator.msg_repo_delete_failed",
                    "The repertoire could not be completely deleted.\nWindows denied access (a file may still be in use).\n\nError: {error}",
                    error=msg,
                ),
            )
            return False, msg

    def import_course_dialog(self):
        """Opens the automated Course Import dialog (Chessable PGN importer)."""
        from opening_fenix.gui.dialogs.course_import_dialog import CourseImportDialog
        dlg = CourseImportDialog(self)
        if dlg.exec():
            if dlg.imported_repo_name:
                self.load_repertoire(dlg.imported_repo_name)

    def import_pgn_file_dialog(self, drawings_only_default: bool = False):
        """Opens a file dialog to select and import a PGN file."""
        if not self.backend.active_repo_name: return
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr_ui("creator.dlg_select_pgn_file_title", "PGN-Datei auswählen"),
            "",
            tr_ui("creator.dlg_select_pgn_file_filter", "PGN-Dateien (*.pgn)")
        )
        if not path: return
        self._start_pgn_import(path, drawings_only_default=drawings_only_default)

    def import_pgn_drawings_file_dialog(self):
        """Opens a file dialog to import only drawings from a PGN file."""
        self.import_pgn_file_dialog(drawings_only_default=True)

    def _extract_valid_drop_paths(self, mime_data) -> List[str]:
        from opening_fenix.gui.widgets.common import extract_dropped_files
        return extract_dropped_files(mime_data, (".pgn", ".zip"))

    def dragEnterEvent(self, event):
        if self._extract_valid_drop_paths(event.mimeData()):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event):
        paths = self._extract_valid_drop_paths(event.mimeData())
        if paths:
            event.acceptProposedAction()
            QTimer.singleShot(0, lambda p=paths: self._handle_dropped_files(p))
        else:
            super().dropEvent(event)

    def _handle_dropped_files(self, paths: List[str]):
        """Routes dropped `.pgn` and `.zip` files to single-PGN import, CourseImportDialog, or Backup import."""
        from opening_fenix.core.services.course_import_service import is_repertoire_backup_zip
        valid = [p for p in paths if os.path.isfile(p) and p.lower().endswith((".pgn", ".zip"))]
        if not valid:
            return

        backup_zips = [p for p in valid if p.lower().endswith(".zip") and is_repertoire_backup_zip(p)]
        if backup_zips:
            from opening_fenix.gui.dialogs.unified_settings_dialog import run_external_backup_import_flow
            active_repo = self.backend.active_repo_name if getattr(self, "backend", None) else None
            main_windows_to_reload = []

            def _close_sessions(target_repo: str):
                if getattr(self, "backend", None) and getattr(self.backend, "active_repo_name", None) == target_repo:
                    self.backend.close()
                for w in QApplication.topLevelWidgets():
                    rm = getattr(w, "repertoire_manager", None)
                    if rm and getattr(rm, "active_repertoire_name", None) == target_repo:
                        main_windows_to_reload.append(w)
                        try:
                            rm.close()
                        except Exception:
                            pass

            target_repo = run_external_backup_import_flow(
                self,
                zip_path=backup_zips[0],
                active_repo=active_repo,
                close_sessions_fn=_close_sessions,
            )
            if target_repo:
                self.load_repertoire(target_repo)
                self.set_board_to_fen(chess.STARTING_FEN)
                for w in QApplication.topLevelWidgets():
                    if hasattr(w, "sorted_repo_names"):
                        w.sorted_repo_names = None
                    if hasattr(w, "refresh_repertoire_buttons"):
                        try:
                            w.refresh_repertoire_buttons()
                        except Exception:
                            pass
                for w in main_windows_to_reload:
                    try:
                        if hasattr(w, "change_repertoire"):
                            w.change_repertoire(target_repo, clear_persistent_stats=True)
                    except Exception:
                        pass
            return

        if len(valid) == 1 and valid[0].lower().endswith(".pgn") and getattr(self.backend, "active_repo_name", None):
            self._start_pgn_import(valid[0])
            return

        from opening_fenix.gui.dialogs.course_import_dialog import CourseImportDialog
        dlg = CourseImportDialog(self)
        dlg.load_files(valid, sync=False)
        if dlg.exec() == QDialog.DialogCode.Accepted and getattr(dlg, "imported_repo_name", None):
            self.load_repertoire(dlg.imported_repo_name)
            self.set_board_to_fen(chess.STARTING_FEN)
            if getattr(self, "training_manager", None):
                self.training_manager.set_repo_visibility(dlg.imported_repo_name, True)

    def paste_pgn_dialog(self, drawings_only_default: bool = False):
        """Opens a multi-line input dialog to paste PGN text."""
        if not self.backend.active_repo_name: return
        text, ok = QInputDialog.getMultiLineText(
            self,
            tr_ui("creator.dlg_paste_pgn_title", "PGN-Text einfügen"),
            tr_ui("creator.dlg_paste_pgn_label", "PGN-Inhalt:")
        )
        if not (ok and text.strip()): return
        
        # Save to temp file
        temp_dir = os.path.join(_cw_mod().get_user_dir(), "tmp")
        if not os.path.exists(temp_dir): os.makedirs(temp_dir, exist_ok=True)
        path = os.path.join(temp_dir, "temp_import.pgn")
        with open(path, "w", encoding="utf-8") as f: f.write(text)
        self._start_pgn_import(path, drawings_only_default=drawings_only_default)

    def paste_pgn_drawings_dialog(self):
        """Opens a multi-line input dialog to import only drawings from pasted PGN text."""
        self.paste_pgn_dialog(drawings_only_default=True)

    def _start_pgn_import(self, pgn_path, drawings_only_default: bool = False):
        """Asks for target level and comment language, then starts the import thread."""
        levels = self.backend.get_repertoire_levels()
        if not levels and not drawings_only_default:
            QMessageBox.warning(
                self,
                tr_ui("creator.dlg_import_title", "Import"),
                tr_ui("creator.dlg_no_levels_msg", "Keine Level gefunden. Bitte erstelle zuerst ein Level in den Einstellungen.")
            )
            return
            
        dlg = QDialog(self)
        dlg.setWindowTitle(tr_ui("creator.dlg_import_pgn_options_title", "PGN Importieren"))
        dlg.setMinimumWidth(scale(400))
        dlg.setStyleSheet(get_bw_glass_style())
        
        v = QVBoxLayout(dlg)
        v.setSpacing(scale(12))
        
        lbl_intro = QLabel(tr_ui("creator.dlg_import_pgn_options_intro", "Wähle das Ziel-Level und die Sprache für die zu importierenden Kommentare:"))
        lbl_intro.setWordWrap(True)
        lbl_intro.setStyleSheet(f"font-size: {scale(13)}px; color: {COLORS['dark_accent']};")
        v.addWidget(lbl_intro)
        
        f_layout = QFormLayout()
        
        c_level = QComboBox()
        for l in levels:
            c_level.addItem(f"Lvl {l['order']}: {l['name']}", userData=l)
        if levels:
            c_level.setCurrentIndex(0)
        
        c_lang = QComboBox()
        c_lang.addItem(tr_ui("creator.comment_lang_auto", "Automatisch (Profil/DE)"), "auto")
        c_lang.addItem("🇩🇪 Deutsch (DE)", "de")
        c_lang.addItem("🇬🇧 English (EN)", "en")
        c_lang.addItem("🇪🇸 Español (ES)", "es")
        c_lang.addItem("🇫🇷 Français (FR)", "fr")
        c_lang.addItem("🇮🇹 Italiano (IT)", "it")
        c_lang.addItem("🇷🇺 Русский (RU)", "ru")
        
        active_lang = getattr(self, "active_comment_lang", "de")
        if active_lang and active_lang != "all":
            idx = c_lang.findData(active_lang.lower())
            if idx >= 0:
                c_lang.setCurrentIndex(idx)
                
        f_layout.addRow(tr_ui("creator.dlg_import_target_level", "Ziel-Level:"), c_level)
        f_layout.addRow(tr_ui("creator.dlg_import_comment_lang", "Kommentar-Sprache:"), c_lang)
        v.addLayout(f_layout)
        
        chk_subvariations = QCheckBox(tr_ui("creator.chk_subvariations_to_comments", "Untervarianten als Text in Kommentare übernehmen"))
        chk_subvariations.setChecked(True)
        chk_subvariations.setToolTip(tr_ui("creator.chk_subvariations_to_comments_tooltip", "Verhindert, dass Nebenvarianten separate Züge im Trainingsbaum erzeugen. Stattdessen werden die Varianten und Notizen formatiert als Text in den Kommentar des Hauptzugs eingefügt."))
        chk_style = f"""
            QCheckBox {{
                font-size: {scale(12)}px;
                color: {COLORS['brown_text']};
                background: transparent;
                border: none;
                padding-top: {scale(4)}px;
                padding-bottom: {scale(4)}px;
            }}
        """
        chk_subvariations.setStyleSheet(chk_style)
        v.addWidget(chk_subvariations)
        dlg.chk_subvariations = chk_subvariations

        chk_drawings_only = QCheckBox(tr_ui("creator.chk_import_drawings_only", "Nur Zeichnungen (Pfeile & Markierungen) importieren"))
        chk_drawings_only.setChecked(drawings_only_default)
        chk_drawings_only.setToolTip(tr_ui(
            "creator.chk_import_drawings_only_tooltip",
            "Importiert ausschließlich Pfeile und Feldmarkierungen ([%cal]/[%csl]) für bereits vorhandene Positionen im Repertoire. Es werden keine neuen Züge, Level oder Textkommentare importiert."
        ))
        chk_drawings_only.setStyleSheet(chk_style)
        v.addWidget(chk_drawings_only)
        dlg.chk_drawings_only = chk_drawings_only

        def _sync_drawings_only_ui(checked: bool):
            c_level.setEnabled(not checked and bool(levels))
            c_lang.setEnabled(not checked)
            chk_subvariations.setEnabled(not checked)

        chk_drawings_only.toggled.connect(_sync_drawings_only_ui)
        _sync_drawings_only_ui(drawings_only_default)
        if not levels:
            chk_drawings_only.setChecked(True)
            chk_drawings_only.setEnabled(False)
        
        h_btns = QHBoxLayout()
        h_btns.addStretch()
        
        btn_cancel = QPushButton(tr_ui("login.cancel", "Abbrechen"))
        btn_cancel.clicked.connect(dlg.reject)
        
        btn_run = QPushButton(tr_ui("creator.btn_import_start", "📥 Importieren"))
        btn_run.setProperty("class", "Primary")
        btn_run.clicked.connect(dlg.accept)
        
        h_btns.addWidget(btn_cancel)
        h_btns.addWidget(btn_run)
        v.addLayout(h_btns)
        
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
            
        drawings_only = chk_drawings_only.isChecked()
        target_lvl = c_level.currentData() or {"name": "", "order": 1}
        target_lang = c_lang.currentData()
        subvariations_as_comments = chk_subvariations.isChecked()
        
        self.p_pgn = QProgressDialog(
            tr_ui("creator.dlg_import_progress_text", "Importiere PGN..."),
            tr_ui("login.cancel", "Abbrechen"),
            0, 100, self
        )
        self.p_pgn.setWindowModality(Qt.WindowModality.WindowModal)
        self.p_pgn.show()
        
        side = self.backend.get_repertoire_color()
        self.w_pgn = PGNImportThread(
            pgn_path, 
            self.backend.active_repo_name, 
            side, 
            target_lvl['name'], 
            target_lvl['order'],
            target_lang=target_lang,
            subvariations_as_comments=subvariations_as_comments,
            drawings_only=drawings_only,
        )
        self.w_pgn.progress_signal.connect(self.p_pgn.setValue)
        self.w_pgn.finished_signal.connect(self._on_pgn_import_finished)
        self.w_pgn.start()

    def _on_pgn_import_finished(self, success, message):
        if hasattr(self, 'p_pgn'): self.p_pgn.close()
        if success:
            self.backend.clear_cache()
            self.backend._fen_index = None
            QTimer.singleShot(0, self._build_fen_index)
            self.update_ui_from_fen(force_details=True)
            self.update_structure_tree()
            self.init_management_slots(preserve_current=True)
            QMessageBox.information(self, tr_ui("creator.dlg_success", "Erfolg"), message)
        else:
            QMessageBox.warning(self, tr_ui("creator.dlg_import_error_title", "Import Fehler"), message)

    def update_structure_tree(self):
        if hasattr(self, "backend") and self.backend:
            self.backend._structure_tree_cache = {}
        pop = getattr(self, "_structure_popover", None)
        if pop is not None and pop.isVisible():
            if not self.backend.active_repo_name:
                pop.hide()
            else:
                lang = getattr(self, "active_comment_lang", "de")
                tree_data = self.backend.get_repertoire_structure_tree(lang=lang)
                pop.set_board_appearance(
                    self.get_setting("theme", "Braun (Klassisch)"),
                    bool(self.board_widget.flipped),
                )
                pop.set_data(
                    tree_data,
                    root_label=tr_ui("variation_popover.start_position", "Start Position"),
                    active_path=self._get_current_variation_path(lang),
                )

    def _get_current_variation_path(self, lang: str):
        d = self.backend.get_position_data(self.board_widget.board.fen()) if self.backend else None
        if not isinstance(d, dict):
            return (None, None, None)
        from opening_fenix.core.utils import parse_variation_name

        def _loc(val):
            if not val:
                return None
            if val == "Sonstiges":
                return "Sonstiges"
            return parse_variation_name(val, lang=lang) if lang else val

        return (
            _loc(d.get("variation_1")),
            _loc(d.get("variation_2")),
            _loc(d.get("variation_3")),
        )

    def open_structure_popover(self):
        if not self.backend.active_repo_name:
            return
        from opening_fenix.gui.widgets.variation_tree_popover import VariationTreePopover
        if getattr(self, "_structure_popover", None) is None:
            self._structure_popover = VariationTreePopover(self)
            self._structure_popover.item_selected.connect(self.on_structure_item_selected)
        lang = getattr(self, "active_comment_lang", "de")
        tree_data = self.backend.get_repertoire_structure_tree(lang=lang)
        bw = self.board_widget
        self._structure_popover.set_board_appearance(
            self.get_setting("theme", "Braun (Klassisch)"),
            bool(bw.flipped),
            custom_light=getattr(bw, "custom_board_light", None),
            custom_dark=getattr(bw, "custom_board_dark", None),
            custom_themes=getattr(bw, "custom_board_themes", None),
            piece_set=getattr(bw, "piece_set", None),
            piece_scale=getattr(bw, "piece_scale", None),
        )
        self._structure_popover.set_data(
            tree_data,
            root_label=tr_ui("variation_popover.start_position", "Start Position"),
            active_path=self._get_current_variation_path(lang),
        )
        self._structure_popover.toggle_below(self.btn_structure, align_right=False)

    def open_lichess_analysis(self):
        if not self.backend.active_repo_name: return
        url = f"https://lichess.org/analysis/{self.board_widget.board.fen().replace(' ', '_')}"
        webbrowser.open(url)

    def on_structure_item_selected(self, payload: dict):
        fen = payload.get("fen")
        if fen:
            self.set_board_to_fen(fen)

    def load_repertoire_dialog(self):
        from opening_fenix.creator.repo_selection_dialog import RepoSelectionDialog
        d = RepoSelectionDialog(self)
        if d.exec():
            if getattr(d, 'is_new_repo', False):
                n = d.selected_repo
                color = getattr(d, 'new_color', 'w')
                if n:
                    self.load_repertoire(n)
                    # Set initial color metadata
                    self.backend.set_meta("color", color)
                    # Ensure UI reflects the color (flip board)
                    self.board_widget.flipped = (color == 'b')
                    self.board_widget.update()
                    self.set_board_to_fen(chess.STARTING_FEN)
                    if self.training_manager:
                        self.training_manager.set_repo_visibility(n, True)
            elif d.selected_repo:
                self.load_repertoire(d.selected_repo)
                self.set_board_to_fen(chess.STARTING_FEN)
                self.init_management_slots(preserve_current=False) # Refresh level dropdown
        else:
            # If no repertoire is currently active, cancel/close returns to previous screen
            if not getattr(self.backend, 'active_repo_name', None) and not getattr(self, 'active_repo_name', None):
                self.close()

    _real_load_repertoire_dialog = load_repertoire_dialog

    def load_repertoire(self, repo_name, training_manager=None, is_test=False):
        """Switches the active repertoire and refreshes all UI components."""
        if hasattr(self, '_structure_popover') and self._structure_popover and self._structure_popover.isVisible():
            self._structure_popover.hide()
        if hasattr(self, 'repo_settings_dialog') and self.repo_settings_dialog:
            self.repo_settings_dialog.close()
        
        # Keep background TaskCenterDialog alive and in sync if open
        from PyQt6 import sip
        if hasattr(self, 'task_center_dialog') and self.task_center_dialog and not sip.isdeleted(self.task_center_dialog):
            if repo_name and hasattr(self.task_center_dialog, 'set_active_repertoire'):
                self.task_center_dialog.set_active_repertoire(repo_name)
        
        if training_manager:
            self.training_manager = training_manager
        
        self.is_test = is_test
        self.clear_search_tab()

        # Stop/disconnect background enrichment and index workers from previous repertoire
        if not hasattr(self, '_retired_threads'):
            self._retired_threads = []
        if hasattr(self, 'enrichment_queue'):
            self.enrichment_queue.clear()
        if hasattr(self, 'enrichment_threads'):
            for t in list(self.enrichment_threads):
                try:
                    t.finished_signal.disconnect()
                except Exception:
                    pass
                try:
                    if t.isRunning():
                        t.wait(50)
                    if t.isRunning():
                        self._retired_threads.append(t)
                        t.finished.connect(lambda thr=t: self._retired_threads.remove(thr) if thr in self._retired_threads else None)
                except Exception:
                    pass
            self.enrichment_threads.clear()
        if hasattr(self, '_lichess_live_timer') and self._lichess_live_timer:
            self._lichess_live_timer.stop()
        if hasattr(self, '_lichess_live_pending'):
            self._lichess_live_pending.clear()
        if hasattr(self, '_lichess_live_fetched'):
            self._lichess_live_fetched.clear()
        if hasattr(self, '_lichess_live_threads'):
            for t in list(self._lichess_live_threads):
                try:
                    t.finished_signal.disconnect()
                except Exception:
                    pass
                try:
                    if t.isRunning():
                        t.wait(50)
                    if t.isRunning():
                        self._retired_threads.append(t)
                        t.finished.connect(lambda thr=t: self._retired_threads.remove(thr) if thr in self._retired_threads else None)
                except Exception:
                    pass
            self._lichess_live_threads.clear()
        if hasattr(self, '_fen_index_thread') and self._fen_index_thread and self._fen_index_thread.isRunning():
            t_idx = self._fen_index_thread
            try:
                t_idx.ready.disconnect()
                t_idx.requestInterruption()
                t_idx.wait(50)
                if t_idx.isRunning():
                    self._retired_threads.append(t_idx)
                    t_idx.finished.connect(lambda thr=t_idx: self._retired_threads.remove(thr) if thr in self._retired_threads else None)
            except Exception:
                pass
            self._fen_index_thread = None
        
        if not repo_name:
            if getattr(self, "engine_thread", None):
                self.engine_thread.reset_game_state()
                if not (hasattr(self, "btn_engine_toggle") and self.btn_engine_toggle.isChecked()):
                    self.engine_thread.release_engine()
            self.active_repo_name = None
            self.backend.close()
            self.backend.active_repo_name = None
            self.setWindowTitle(tr_ui("creator.window_title_no_repo_loaded", "Creator - Kein Repertoire geladen"))
            if hasattr(self, 'btn_load_repo') and self.btn_load_repo:
                self.btn_load_repo.update_repo(None)
            self.update_structure_tree()
            self.overhaul_active = False
            self.overhaul_paused = True
            self.overhaul_start = None
            self.init_management_slots(preserve_current=False)
            self.board_widget.update()
            return
            
        self.active_repo_name = repo_name
        self.config["last_active_repertoire"] = repo_name
        self.save_config()
        try:
            self.backend.load_repertoire(repo_name, is_test)
        except DatabaseCorruptedException as e:
            logger.error(f"CreatorWindow: Failed to load corrupted repertoire '{repo_name}': {e}")
            QMessageBox.critical(
                self,
                tr_ui("main.dlg_db_defective_title", "Database corrupted"),
                tr_ui(
                    "creator.msg_repo_corrupted_load",
                    "The repertoire '{name}' is corrupted and cannot be loaded.\n\nError: {error}",
                    name=repo_name,
                    error=e,
                ),
            )
            self.load_repertoire(None)
            return
        if getattr(self, "engine_thread", None):
            self.engine_thread.reset_game_state()
        self._load_saved_elo_or_autoselect()
        self._load_saved_comment_lang_or_autoselect()
        if hasattr(self, 'btn_load_repo') and self.btn_load_repo:
            self.btn_load_repo.update_repo(repo_name)
        self.update_structure_tree()
        
        # Load persistent overhaul session for the newly loaded repertoire
        session_dt = self.backend.get_overhaul_session_start() if self.backend else None
        if session_dt:
            self.overhaul_start = session_dt
            self.overhaul_active = True
            self.overhaul_paused = True
        else:
            self.overhaul_start = None
            self.overhaul_active = False
            self.overhaul_paused = True

        self.init_management_slots(preserve_current=False)
        self._kontrolle_tab_dirty = False
        cur_tab_widget = self.tabs.currentWidget() if hasattr(self, "tabs") and self.tabs else None
        if cur_tab_widget is not None and cur_tab_widget == getattr(self, "tab_holes", None):
            self._holes_tab_dirty = False
            self.update_hole_variation_combo()
            self.update_hole_data_warning()
            if hasattr(self, '_refresh_hole_hub_level_availability'):
                self._refresh_hole_hub_level_availability()
            if hasattr(self, '_refresh_hole_exemption_ui'):
                self._refresh_hole_exemption_ui()
        else:
            self._holes_tab_dirty = True
        self.setWindowTitle(f"Creator - {repo_name}")
        self.board_widget.flipped = (self.backend.get_repertoire_color() == 'b')
        self.board_widget.update()
        # Rebuild FEN index on the next idle tick (after UI is fully rendered)
        # singleShot(0) = "as soon as current call stack finishes" — no blocking, no arbitrary wait
        self.backend._fen_index = None   # invalidate old index immediately
        QTimer.singleShot(0, self._build_fen_index)

        # Trigger delayed Fair Play check (2.5 seconds after repertoire load)
        QTimer.singleShot(2500, self.trigger_lichess_lockout_check)

    def new_repertoire_dialog(self):
        d = NewRepertoireDialog(self)
        if d.exec():
            n, color = d.get_data()
            if n:
                self.load_repertoire(n)
                # Set initial color metadata
                self.backend.set_meta("color", color)
                # Ensure UI reflects the color (flip board)
                self.board_widget.flipped = (color == 'b')
                self.board_widget.update()
                self.set_board_to_fen(chess.STARTING_FEN)
                if self.training_manager:
                    self.training_manager.set_repo_visibility(n, True)

    def update_board_arrows(self, candidates=None, pos_prio_map=None):
        self.board_widget.explorer_arrows = []
        if isinstance(pos_prio_map, dict):
            self._last_pos_prio_map = dict(pos_prio_map)
        if not self.chk_a.isChecked():
            self.board_widget.update()
            return

        from opening_fenix.gui.widgets.board_widget import compute_creator_move_arrow_visuals

        cs = candidates if isinstance(candidates, list) else self.backend.get_candidate_moves(self.board_widget.board.fen())
        repo_moves = [c for c in cs if c.get('is_repo')]
        if not repo_moves:
            self.board_widget.update()
            return

        prio_lookup = pos_prio_map if isinstance(pos_prio_map, dict) else getattr(self, "_last_pos_prio_map", {})
        base_col = getattr(self.board_widget, "creator_move_arrow_color", QColor("#143C96"))
        if not isinstance(base_col, QColor) or not base_col.isValid():
            base_col = QColor("#143C96")
        base_opacity = getattr(self.board_widget, "creator_move_arrow_opacity", 87)
        base_thickness = getattr(self.board_widget, "creator_move_arrow_thickness", 50)
        prio_mode = getattr(self.board_widget, "creator_move_arrow_prio_mode", "opacity")
        prio_op_str = getattr(self.board_widget, "creator_move_arrow_prio_opacity_strength", 80)
        prio_thk_str = getattr(self.board_widget, "creator_move_arrow_prio_thickness_strength", 55)

        scored = []
        for c in repo_moves:
            raw_p = prio_lookup.get(c['uci']) if isinstance(prio_lookup, dict) else None
            if raw_p is None:
                raw_p = c.get('priority')
            try:
                score = float(raw_p) if raw_p is not None else 0.0
            except (TypeError, ValueError):
                score = 0.0
            if score < 0.0:
                score = 0.0
            scored.append((score, c))

        max_score = max((s for s, _ in scored), default=0.0)
        # Draw lowest pos. prio first so highest pos. prio arrow renders cleanly on top
        scored.sort(key=lambda pair: pair[0])

        for score, c in scored:
            ratio = (score / max_score) if max_score > 0.0 else 1.0
            eff_op, eff_t_scale = compute_creator_move_arrow_visuals(
                ratio,
                base_opacity=base_opacity,
                base_thickness=base_thickness,
                prio_mode=prio_mode,
                opacity_strength=prio_op_str,
                thickness_strength=prio_thk_str,
            )
            col = QColor(base_col.red(), base_col.green(), base_col.blue(), int(round(255 * (eff_op / 100.0))))
            self.board_widget.explorer_arrows.append((chess.Move.from_uci(c['uci']), col, eff_t_scale))
        self.board_widget.update()

    def init_icons(self):
        self.piece_icons = {}
        for c in ['w', 'b']:
            for p in ['P', 'N', 'B', 'R', 'Q', 'K']:
                path = os.path.join(get_base_path(), "assets", "pieces", f"{c}{p}.svg")
                if os.path.exists(path): self.piece_icons[f"{c}{p}"] = QIcon(path)

    def init_sounds(self):
        vol = self.config.get("master_volume", 100)
        vol_float = volume_percent_to_gain(vol)
        _WinAsyncSoundEffect = None
        if sys.platform == "win32":
            try:
                from opening_fenix.gui.main_window import _WinAsyncSoundEffect as _WASE
                _WinAsyncSoundEffect = _WASE
            except Exception:
                _WinAsyncSoundEffect = None
        for s in ["move", "capture"]:
            path = os.path.join(get_base_path(), "assets", "sounds", f"{s}.wav")
            if os.path.exists(path):
                if _WinAsyncSoundEffect is not None:
                    self.sounds[s] = _WinAsyncSoundEffect(s, os.path.abspath(path), vol_float)
                else:
                    eff = QSoundEffect()
                    eff.setSource(QUrl.fromLocalFile(os.path.abspath(path)))
                    eff.setVolume(vol_float)
                    self.sounds[s] = eff

    def play_sound(self, n):
        if n in self.sounds: self.sounds[n].play()

    def set_master_volume(self, volume):
        if hasattr(self, 'sounds'):
            gain = volume_percent_to_gain(volume)
            for sound in self.sounds.values():
                sound.setVolume(gain)

    def _sync_engine_background_state(self, immediate_if_idle: bool = False):
        if not getattr(self, "engine_thread", None):
            return
        app = QApplication.instance()
        app_inactive = app is not None and app.applicationState() != Qt.ApplicationState.ApplicationActive
        minimized_or_hidden = bool(self.isMinimized() or not self.isVisible())
        is_bg = bool(app_inactive or minimized_or_hidden)
        self.engine_thread.set_background_mode(
            is_bg,
            release_immediately_if_idle=bool((immediate_if_idle or minimized_or_hidden) and is_bg),
        )

    def _on_application_state_changed(self, state):
        self._sync_engine_background_state(immediate_if_idle=False)

    def init_engine(self):
        ep = self.config.get("engine_path", "")
        if ep and os.path.exists(ep):
            threads = int(self.combo_threads.currentText())
            depth = int(self.combo_depth.currentText())
            hash_size = resolve_engine_hash(self.config.get("engine_hash"))
            multipv = int(self.combo_lines.currentText())
            
            self.engine_thread = _cw_mod().EngineThread(ep, threads=threads, depth=depth, hash_size=hash_size, multipv=multipv)
            self.engine_thread.info_signal.connect(self.update_engine_output)
            self.engine_thread.db_update_signal.connect(self.on_db_update)
            self.engine_thread.analysis_finished_signal.connect(self.on_engine_analysis_finished)
            if hasattr(self.engine_thread, "cache_snapshot_signal"):
                self.engine_thread.cache_snapshot_signal.connect(self.on_engine_cache_snapshot)
            self.engine_thread.start()
            self._sync_engine_background_state(immediate_if_idle=False)

    def _get_engine_cache(self):
        cache = getattr(self, "_engine_cache_service", None)
        if cache is None:
            from opening_fenix.core.services.engine_cache_service import EngineCacheService
            cache = EngineCacheService()
            self._engine_cache_service = cache
        return cache

    def _get_cloud_eval_worker(self):
        worker = getattr(self, "_cloud_eval_worker", None)
        if worker is None:
            from opening_fenix.core.services.cloud_eval_service import CloudEvalWorker
            worker = CloudEvalWorker(self)
            worker.cloud_eval_ready.connect(self._on_cloud_eval_ready)
            worker.start()
            self._cloud_eval_worker = worker
        return worker

    def showEvent(self, event):
        super().showEvent(event)
        self._is_closing = False
        arrow_flt = getattr(self, '_arrow_key_filter', None)
        if arrow_flt is not None:
            arrow_flt.attach()
        self._sync_engine_background_state(immediate_if_idle=False)
        if hasattr(self, 'custom_title_bar') and self.custom_title_bar:
            self.custom_title_bar.update_maximize_button()
        # Synchronously adjust board to match current window size BEFORE painting
        self.trigger_board_adjust()
        # Restore updates so first paint is already at the correct, final size
        self.setUpdatesEnabled(True)
        QTimer.singleShot(0, lambda: set_consistent_icon(self))
        QTimer.singleShot(0, self.trigger_board_adjust)
        if not getattr(self, '_initial_show_done', False):
            self._initial_show_done = True
            if hasattr(self, 'windowHandle') and self.windowHandle():
                try:
                    self.windowHandle().screenChanged.connect(self._on_screen_changed)
                except Exception:
                    pass

    def _on_screen_changed(self, screen):
        ctrl = getattr(self, '_board_corner_controller', None)
        if ctrl is not None:
            ctrl.reset()
            return
        self._auto_size_board = True
        self.trigger_board_adjust()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._sync_engine_background_state(immediate_if_idle=True)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            if hasattr(self, 'custom_title_bar') and self.custom_title_bar:
                self.custom_title_bar.update_maximize_button()
            if not self.isMinimized():
                ctrl = getattr(self, '_board_corner_controller', None)
                if ctrl is not None:
                    ctrl.reset()
                else:
                    self._auto_size_board = True
                    self.trigger_board_adjust()
            self._sync_engine_background_state(immediate_if_idle=self.isMinimized())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.trigger_board_adjust()

    def trigger_board_adjust(self):
        if not hasattr(self, 'board_panel') or not hasattr(self, 'main_splitter'):
            return

        ctrl = getattr(self, '_board_corner_controller', None)
        if ctrl is not None and ctrl.apply_clamped_if_active():
            return

        if getattr(self, '_auto_size_board', True):
            h = self.main_splitter.height()
            total_w = self.main_splitter.width()
            if h > 50 and total_w > 100:
                margin_x = 0
                if hasattr(self, 'board_container') and self.board_container.layout():
                    m = self.board_container.layout().contentsMargins()
                    margin_x = m.left() + m.right()
                desired_board_w = h + margin_x
                min_tools_w = scale(280)
                handle_w = self.main_splitter.handle(1).width() if self.main_splitter.count() > 1 and self.main_splitter.handle(1) else scale(5)
                avail_w = max(0, total_w - handle_w)

                if avail_w >= desired_board_w + min_tools_w:
                    desired_tools_w = avail_w - desired_board_w
                else:
                    desired_tools_w = min_tools_w
                    desired_board_w = max(scale(300), avail_w - desired_tools_w)

                self.main_splitter.blockSignals(True)
                self.main_splitter.setSizes([int(desired_board_w), int(desired_tools_w)])
                self.main_splitter.blockSignals(False)

        self.board_panel.adjust_size()
        if hasattr(self, 'board_widget') and self.board_widget:
            self.board_widget.update()

    def _has_blocking_overlay(self) -> bool:
        for attr in ("lockout_overlay", "creator_tour"):
            ov = getattr(self, attr, None)
            if ov is not None and not sip.isdeleted(ov) and ov.isVisible():
                return True
        return False

    def reload_keybindings(self):
        """Reloads keyboard shortcuts and drawing modifiers from active config."""
        from opening_fenix.core.keybindings import get_keybindings
        raw_kb = self.get_setting("keybindings") if hasattr(self, "get_setting") else None
        self._keybindings = get_keybindings(raw_kb)
        if hasattr(self, "board_widget") and self.board_widget and hasattr(self.board_widget, "set_drawing_keybindings"):
            raw_draw = self.get_setting("drawing_keybindings") if hasattr(self, "get_setting") else None
            self.board_widget.set_drawing_keybindings(raw_draw)

    def _trigger_tree_arrow(self, obj, event, is_down: bool) -> bool:
        from PyQt6.QtGui import QKeyEvent
        if is_down:
            count = self.tree_widget.topLevelItemCount()
            has_selection = (
                self.tree_widget.currentItem() is not None
                and bool(self.tree_widget.selectedItems())
            )
            if count >= 2 and not has_selection:
                target = self.tree_widget.topLevelItem(1)
                if target is not None:
                    if self.focusWidget() != self.tree_widget:
                        self.tree_widget.setFocus()
                    self.tree_widget.setCurrentItem(target)
                    target.setSelected(True)
                    self.tree_widget.scrollToItem(target)
                    return True

        target_key = Qt.Key.Key_Down if is_down else Qt.Key.Key_Up
        send_ev = event if event.key() == target_key else QKeyEvent(
            QEvent.Type.KeyPress, target_key, Qt.KeyboardModifier.NoModifier
        )
        if obj == self.tree_widget and event.key() == target_key:
            return False
        if self.focusWidget() == self.tree_widget and event.key() == target_key:
            return True

        self.tree_widget.setFocus()
        self._processing_event = True
        arrow_flt = getattr(self, '_arrow_key_filter', None)
        if arrow_flt is not None:
            arrow_flt._dispatching = True
        try:
            QApplication.sendEvent(self.tree_widget, send_ev)
        finally:
            if arrow_flt is not None:
                arrow_flt._dispatching = False
            self._processing_event = False
        return True

    def _handle_arrow_key(self, obj, event) -> bool:
        if self._has_blocking_overlay():
            return event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down)

        from opening_fenix.core.keybindings import get_keybindings
        from opening_fenix.gui.widgets.common import key_event_to_sequence_str

        bindings = getattr(self, "_keybindings", None)
        if not isinstance(bindings, dict):
            bindings = get_keybindings(self.get_setting("keybindings") if hasattr(self, "get_setting") else None)
            self._keybindings = bindings

        seq = key_event_to_sequence_str(event)
        if seq:
            if seq == bindings.get("creator.next_variation"):
                return self._trigger_tree_arrow(obj, event, is_down=True)
            if seq == bindings.get("creator.prev_variation"):
                return self._trigger_tree_arrow(obj, event, is_down=False)
            if seq == bindings.get("creator.prev_move"):
                self.go_back()
                return True
            if seq == bindings.get("creator.next_move"):
                self.go_forward()
                return True
            if seq == bindings.get("creator.toggle_engine"):
                if hasattr(self, "toggle_engine_click"):
                    self.toggle_engine_click()
                    return True
            if seq == bindings.get("creator.flip_board"):
                if hasattr(self, "board_widget") and self.board_widget:
                    self.board_widget.flipped = not self.board_widget.flipped
                    self.board_widget.update()
                    return True
            if seq == bindings.get("creator.variation_tree"):
                if hasattr(self, "open_structure_popover"):
                    self.open_structure_popover()
                    return True
            if seq == bindings.get("creator.open_lichess"):
                if hasattr(self, "open_lichess_analysis"):
                    self.open_lichess_analysis()
                    return True
            if seq == bindings.get("creator.clear_drawings"):
                if hasattr(self, "board_widget") and self.board_widget:
                    self.board_widget.clear_user_drawings()
                    return True
            if seq == bindings.get("global.open_settings"):
                if hasattr(self, "open_repo_settings"):
                    self.open_repo_settings()
                    return True
        return False

    def eventFilter(self, obj, event):
        etype = event.type()
        if etype not in (
            QEvent.Type.KeyPress,
            QEvent.Type.Resize,
            QEvent.Type.MouseButtonDblClick,
            QEvent.Type.MouseButtonRelease,
        ):
            return False

        if etype == QEvent.Type.Resize and obj is getattr(self, "card_hole_main", None):
            if hasattr(self, "_update_hole_responsive_layout"):
                self._update_hole_responsive_layout()
            return False

        if etype == QEvent.Type.MouseButtonDblClick and hasattr(self, 'main_splitter') and self.main_splitter:
            try:
                handle = self.main_splitter.handle(1)
                if obj == handle:
                    ctrl = getattr(self, '_board_corner_controller', None)
                    if ctrl is not None:
                        ctrl.reset()
                    else:
                        self._auto_size_board = True
                        self.main_splitter.setStretchFactor(0, 1)
                        self.main_splitter.setStretchFactor(1, 1)
                        self.trigger_board_adjust()
                    return True
            except Exception:
                pass

        if etype == QEvent.Type.Resize:
            if obj == getattr(self, 'table_common_moves', None):
                self.resize_common_moves_columns()
            sec_card = getattr(self, 'secondary_db_card', None)
            if sec_card is not None and (obj == sec_card or obj == getattr(sec_card, 'table', None)):
                sec_card.resize_columns()
            if obj == getattr(self, 'table_engine', None):
                self.adjust_engine_columns()

        from PyQt6.QtWidgets import QLineEdit
        if hasattr(self, '_processing_event') and self._processing_event:
            return False
            
        if etype == QEvent.Type.KeyPress:
            arrow_flt = getattr(self, '_arrow_key_filter', None)
            if arrow_flt is not None and arrow_flt.handle_key_event(obj, event):
                return True
        if event.type() == QEvent.Type.MouseButtonRelease:
            # Check if click is on one of our settings boxes (now through the internal lineEdit)
            watched_combos = [self.combo_depth, self.combo_threads, self.combo_lines, self.combo_hash]
            if hasattr(self, 'combo_transpos_depth'):
                watched_combos.append(self.combo_transpos_depth)
            if isinstance(obj, QLineEdit) and obj.parent() in watched_combos:
                # Trigger the dropdown menu
                obj.parent().showPopup()
                return True

        return super().eventFilter(obj, event)

    def repolish(self, widget):
        if widget:
            widget.style().unpolish(widget)
            widget.style().polish(widget)

    def open_repertoire_folder(self):
        """Opens the active repertoire's folder in Windows Explorer."""
        repo_name = self.backend.active_repo_name
        if not repo_name:
            return
        
        from opening_fenix.core.utils import get_repertoire_dir
        path = get_repertoire_dir(repo_name)
        
        if os.path.exists(path):
            os.startfile(path)
        else:
            QMessageBox.warning(
                self,
                tr_ui("main.dlg_folder_not_found_title", "Folder not found"),
                tr_ui("main.dlg_folder_not_found_text", "The repertoire folder could not be found:\n{path}", path=path),
            )

    def open_repertoire_statistics(self):
        """Opens the Repertoire Statistics & Insights dialog."""
        repo_name = self.backend.active_repo_name
        if not repo_name:
            return
        
        from opening_fenix.gui.dialogs.stats_dialog import RepertoireStatisticsDialog
        active_prof = getattr(self, 'profile_name', None)
        if not active_prof and hasattr(self, 'training_manager') and self.training_manager:
            active_prof = getattr(self.training_manager, 'profile_name', None)
        dlg = RepertoireStatisticsDialog(
            parent=self,
            repo_name=repo_name,
            is_test=self.backend.is_test,
            profile_name=active_prof
        )
        dlg.exec()

    def _hole_primary_btn_style(self, dirty: bool = False, radius: int = 15) -> str:
        """Restrained, decent warm-terracotta glass style for primary scan/action buttons."""
        bg = "#fde8d3" if dirty else "rgba(211, 84, 0, 0.12)"
        border_w = "1.5px" if dirty else "1px"
        border_col = "rgba(211, 84, 0, 0.60)" if dirty else "rgba(211, 84, 0, 0.36)"
        rad = max(6, scale(radius) - 2)
        return f"""
            QPushButton {{
                background-color: {bg};
                color: #9a3412;
                border: {border_w} solid {border_col};
                border-radius: {rad}px;
                padding: 0 {scale(14)}px;
                font-weight: 600;
                font-size: {scale(13)}px;
            }}
            QPushButton:hover {{
                background-color: rgba(211, 84, 0, 0.20);
                border-color: rgba(211, 84, 0, 0.62);
                color: #7c2d12;
            }}
            QPushButton:pressed {{
                background-color: rgba(211, 84, 0, 0.28);
            }}
            QPushButton:disabled {{
                background-color: rgba(0, 0, 0, 0.04);
                color: rgba(62, 39, 35, 0.35);
                border-color: rgba(62, 39, 35, 0.10);
            }}
            {get_tooltip_style()}
        """

    def _hole_stop_btn_style(self, radius: int = 15) -> str:
        """Soft crimson tint for active scan cancellation."""
        rad = max(6, scale(radius) - 2)
        return f"""
            QPushButton {{
                background-color: rgba(220, 38, 38, 0.10);
                color: #b91c1c;
                border: 1px solid rgba(220, 38, 38, 0.42);
                border-radius: {rad}px;
                padding: 0 {scale(14)}px;
                font-weight: 600;
                font-size: {scale(13)}px;
            }}
            QPushButton:hover {{
                background-color: rgba(220, 38, 38, 0.18);
                border-color: rgba(220, 38, 38, 0.65);
            }}
            {get_tooltip_style()}
        """

    def _hole_ghost_btn_style(self, radius: int = 15) -> str:
        """Clean frosted secondary/ghost button style."""
        rad = max(6, scale(radius) - 2)
        return f"""
            QPushButton {{
                background-color: rgba(255, 255, 255, 0.56);
                color: {COLORS['brown_text']};
                border: 1px solid rgba(62, 39, 35, 0.14);
                border-radius: {rad}px;
                padding: 0 {scale(12)}px;
                font-weight: 600;
                font-size: {scale(12)}px;
            }}
            QPushButton:hover {{
                background-color: rgba(255, 255, 255, 0.85);
                border-color: rgba(211, 84, 0, 0.38);
                color: #9a3412;
            }}
            QPushButton:disabled {{
                background-color: rgba(255, 255, 255, 0.25);
                color: rgba(62, 39, 35, 0.35);
                border-color: rgba(62, 39, 35, 0.08);
            }}
            {get_tooltip_style()}
        """

    def _hole_gear_btn_style(self) -> str:
        rad = max(6, scale(15) - 2)
        return f"""
            QPushButton {{
                background-color: rgba(255, 255, 255, 0.56);
                border: 1px solid rgba(62, 39, 35, 0.14);
                border-radius: {rad}px;
                padding: 0px;
            }}
            QPushButton:hover {{
                background-color: rgba(255, 255, 255, 0.88);
                border-color: rgba(211, 84, 0, 0.42);
            }}
            {get_tooltip_style()}
        """

    def _hole_inline_ignore_btn_style(self) -> str:
        return f"""
            QPushButton {{
                background-color: transparent;
                color: rgba(62, 39, 35, 0.40);
                border: none;
                border-radius: {scale(11)}px;
                padding: 0px;
            }}
            QPushButton:hover {{
                background-color: rgba(220, 38, 38, 0.10);
                color: #b91c1c;
            }}
            {get_tooltip_style()}
        """

    def _hole_combo_style(self, bold: bool = False, font_size: int = 12, height: int = 28) -> str:
        """Explicit frosted-glass QComboBox styling with crisp border and chevron icon."""
        fw = "600" if bold else "normal"
        rad = scale(max(10, height // 2))
        return f"""
            QComboBox {{
                background-color: rgba(255, 255, 255, 0.72);
                color: {COLORS['brown_text']};
                border: 1px solid rgba(62, 39, 35, 0.16);
                border-radius: {rad}px;
                padding: 0 {scale(24)}px 0 {scale(10)}px;
                min-height: {scale(height)}px;
                max-height: {scale(height)}px;
                font-size: {scale(font_size)}px;
                font-weight: {fw};
            }}
            QComboBox:hover {{
                background-color: rgba(255, 255, 255, 0.92);
                border-color: rgba(211, 84, 0, 0.42);
            }}
            QComboBox:disabled {{
                background-color: rgba(255, 255, 255, 0.34);
                color: #78716c;
                border: 1px solid rgba(62, 39, 35, 0.09);
            }}
            QComboBox::drop-down {{
                border: none;
                width: {scale(20)}px;
                subcontrol-origin: padding;
                subcontrol-position: center right;
            }}
            QComboBox::down-arrow {{
                image: url("{get_chevron_icon_path()}");
                width: {scale(10)}px;
                height: {scale(10)}px;
            }}
            QComboBox::down-arrow:disabled {{
                image: none;
            }}
            {get_tooltip_style()}
        """

    def _update_hole_responsive_layout(self):
        """Reflows Hub Tier-1 cards and Results filter rows cleanly between narrow (~500px) and wide (~720px+) panes."""
        card = getattr(self, "card_hole_main", None)
        if not card:
            return
        w = card.width()

        tier1_grid = getattr(self, "hole_hub_tier1_grid", None)
        c1 = getattr(self, "hub_card_holes", None)
        c2 = getattr(self, "hub_card_unanswered", None)
        if tier1_grid is not None and c1 is not None and c2 is not None:
            two_col = (w >= scale(660))
            if getattr(self, "_hole_hub_two_col", None) != two_col:
                self._hole_hub_two_col = two_col
                tier1_grid.removeWidget(c1)
                tier1_grid.removeWidget(c2)
                if two_col:
                    tier1_grid.addWidget(c1, 0, 0)
                    tier1_grid.addWidget(c2, 0, 1)
                    tier1_grid.setColumnStretch(0, 1)
                    tier1_grid.setColumnStretch(1, 1)
                else:
                    tier1_grid.addWidget(c1, 0, 0)
                    tier1_grid.addWidget(c2, 1, 0)
                    tier1_grid.setColumnStretch(0, 1)
                    tier1_grid.setColumnStretch(1, 0)

        f_grid = getattr(self, "hole_filter_grid", None)
        r_params = getattr(self, "hole_filter_row_params", None)
        r_scope = getattr(self, "hole_filter_row_scope", None)
        if f_grid is not None and r_params is not None and r_scope is not None:
            one_row = (w >= scale(720))
            if getattr(self, "_hole_filter_one_row", None) != one_row:
                self._hole_filter_one_row = one_row
                f_grid.removeWidget(r_params)
                f_grid.removeWidget(r_scope)
                if one_row:
                    f_grid.addWidget(r_params, 0, 0)
                    f_grid.addWidget(r_scope, 0, 1)
                    f_grid.setColumnStretch(0, 0)
                    f_grid.setColumnStretch(1, 1)
                else:
                    f_grid.addWidget(r_params, 0, 0)
                    f_grid.addWidget(r_scope, 1, 0)
                    f_grid.setColumnStretch(0, 1)
                    f_grid.setColumnStretch(1, 0)

