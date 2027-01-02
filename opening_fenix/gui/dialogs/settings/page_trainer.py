from typing import Dict

from PyQt6 import sip
from PyQt6.QtWidgets import (
    QVBoxLayout, QHBoxLayout, QWidget, QLabel, QScrollArea, QFrame, QGroupBox, QPushButton, QCheckBox, QMessageBox, QTextEdit, QGridLayout, 
    QSizePolicy, QLayout
)
from PyQt6.QtCore import Qt, QTimer, QEvent
from PyQt6.QtGui import QFont, QFontMetrics

from opening_fenix.core.utils import (
    get_elo_display
)
from opening_fenix.core.translation import tr_ui, tr_widget
from opening_fenix.core.services.repertoire_core_service import (
    RepertoireService, get_repertoire_meta_fast
)
from opening_fenix.gui.scaling import scale


from opening_fenix.gui.widgets.controls import (
    NoWheelComboBox, NoWheelSpinBox,
)
from opening_fenix.gui.dialogs.settings.subdialogs import (
    _detached_threads_keepalive, get_cached_scaled_pixmap,
    TrainerRepoStatsWorker, RepertoireConfigCard,
)


class TrainerPagesMixin:
    # ─── PAGE 3.1: Repertoire Configuration (Trainer) ───────────────────────

    def init_page_trainer_repos(self, page):
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(16))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("settings.nav_trainer_repos", "📚 Repertoire-Konfiguration"),
            tr_ui("settings.trainer_repos_page_sub", "Aktiviere deine Trainings-Kurse, wähle das aktive Ziel-Level pro Kurs und prüfe detaillierte Repertoire-Statistiken."),
            badge_text=tr_ui("settings.badge_trainer_repos", "🎯 Trainer · Kurse"),
            help_topic_id="levels",
        ))

        # Repertoire-Cards Bereich mit weißem Hintergrund
        g_cards = QGroupBox(tr_widget("settings.repo_selection_title", "📂 Repertoire Auswahl & Status"))
        v_cards = QVBoxLayout(g_cards)
        v_cards.setContentsMargins(scale(12), scale(12), scale(12), scale(12))
        v_cards.setSpacing(0)
        
        self.scroll_trainer_cards = QScrollArea()
        self.scroll_trainer_cards.setObjectName("TrainerCardsScroll")
        self.scroll_trainer_cards.setWidgetResizable(True)
        # Height sized to accommodate 2.5 rows of extended repertoire cards
        self.scroll_trainer_cards.setMinimumHeight(scale(450))
        self.scroll_trainer_cards.setMaximumHeight(scale(460))
        self.scroll_trainer_cards.viewport().setObjectName("qt_scrollarea_viewport")
        self.scroll_cards = self.scroll_trainer_cards

        self.trainer_cards_container = QWidget()
        self.trainer_cards_container.setObjectName("TrainerCardsContainer")
        self.trainer_cards_layout = QGridLayout(self.trainer_cards_container)
        self.trainer_cards_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.trainer_cards_layout.setContentsMargins(scale(4), scale(4), scale(4), scale(4))
        self.trainer_cards_layout.setSpacing(scale(10))
        self.card_layout = self.trainer_cards_layout
        self.card_container = self.trainer_cards_container

        self.refresh_trainer_repertoire_cards()
        self._trainer_cards_dirty = False

        self.scroll_trainer_cards.setWidget(self.trainer_cards_container)
        self.scroll_trainer_cards.viewport().installEventFilter(self)
        v_cards.addWidget(self.scroll_trainer_cards)
        layout.addWidget(g_cards)

        # Repertoire Informationen (Vollständige Anzeige mit Cover, Farbe, Elo, Kommentaren, Levels & Beschreibung)
        self.grp_trainer_details = QGroupBox(tr_widget("settings.repo_info_title", "ℹ️ Repertoire Informationen"))
        self.grp_trainer_details.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.MinimumExpanding)
        self.grp_info = self.grp_trainer_details
        info_outer_layout = QVBoxLayout(self.grp_trainer_details)
        info_outer_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        info_outer_layout.setContentsMargins(scale(16), scale(14), scale(16), scale(14))
        info_outer_layout.setSpacing(0)

        # Empty State Placeholder
        self.info_empty_widget = QWidget()
        empty_layout = QVBoxLayout(self.info_empty_widget)
        empty_layout.setContentsMargins(scale(10), scale(20), scale(10), scale(20))
        empty_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_info_empty = QLabel(tr_ui("settings.select_repo_to_show_data", "Wähle ein Repertoire aus, um Daten anzuzeigen"))
        self.lbl_info_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_info_empty.setStyleSheet(f"color: #64748b; font-size: {scale(13)}px; font-weight: 600; font-style: italic; background: transparent;")
        empty_layout.addWidget(self.lbl_info_empty)
        info_outer_layout.addWidget(self.info_empty_widget)

        # Full Content Widget
        self.info_content_widget = QWidget()
        info_main_layout = QHBoxLayout(self.info_content_widget)
        info_main_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        info_main_layout.setContentsMargins(0, 0, 0, 0)
        info_main_layout.setSpacing(scale(24))

        # Linke Spalte (Cover, Name, Farbe, Meta Pill [Datenbank Elo, Kommentare], Level-Liste)
        left_col_widget = QWidget()
        left_col_widget.setFixedWidth(scale(180))
        left_col = QVBoxLayout(left_col_widget)
        left_col.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        left_col.setContentsMargins(0, 0, 0, 0)
        left_col.setSpacing(scale(8))

        self.lbl_info_cover = QLabel()
        self.lbl_info_cover.setFixedSize(scale(180), scale(180))
        self.lbl_info_cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        left_col.addWidget(self.lbl_info_cover)

        self.lbl_trainer_repo_name = QLabel("-")
        self.lbl_trainer_repo_name.setWordWrap(True)
        self.lbl_trainer_repo_name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_trainer_repo_name.setStyleSheet(f"font-weight: 800; font-size: {scale(15)}px; color: #0f172a;")
        self.lbl_name = self.lbl_trainer_repo_name
        left_col.addWidget(self.lbl_trainer_repo_name)

        self.lbl_color = QLabel("-")
        self.lbl_color.setWordWrap(True)
        self.lbl_color.setAlignment(Qt.AlignmentFlag.AlignCenter)
        left_col.addWidget(self.lbl_color)

        self.meta_pill = QFrame()
        self.meta_pill.setStyleSheet(f"background: #f8fafc; border: 1px solid #e2e8f0; border-radius: {scale(10)}px;")
        meta_lay = QVBoxLayout(self.meta_pill)
        meta_lay.setContentsMargins(scale(10), scale(8), scale(10), scale(8))
        meta_lay.setSpacing(scale(4))

        self.lbl_db_info = QLabel("-")
        self.lbl_db_info.setWordWrap(True)
        self.lbl_db_info.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_db_info.setStyleSheet(f"color: #334155; font-size: {scale(11)}px; font-weight: 700; background: transparent; border: none;")

        self.lbl_comment_stats = QLabel("-")
        self.lbl_comment_stats.setWordWrap(True)
        self.lbl_comment_stats.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_comment_stats.setStyleSheet(f"color: #334155; font-size: {scale(11)}px; font-weight: 700; background: transparent; border: none;")

        meta_lay.addWidget(self.lbl_db_info)
        meta_lay.addWidget(self.lbl_comment_stats)
        left_col.addWidget(self.meta_pill)

        self.lbl_levels = QLabel("-")
        self.levels_container = QWidget()
        self.levels_layout = QVBoxLayout(self.levels_container)
        self.levels_layout.setContentsMargins(0, 0, 0, 0)
        self.levels_layout.setSpacing(scale(6))
        left_col.addWidget(self.levels_container)

        self.lbl_depth = QLabel("-")
        self.lbl_moves = QLabel("-")
        self.lbl_depth.hide()
        self.lbl_moves.hide()

        left_col.addStretch(1)

        info_main_layout.addWidget(left_col_widget, 0)

        # Rechte Spalte (Beschreibung - lesbar und rahmenlos)
        self.txt_trainer_description = QTextEdit()
        self.txt_trainer_description.setReadOnly(True)
        self.txt_trainer_description.setPlaceholderText(tr_ui("settings.no_description", "Keine Beschreibung vorhanden."))
        self.txt_trainer_description.setStyleSheet(
            f"background: #f8fafc; border: 1px solid #f1f5f9; border-radius: {scale(8)}px; padding: {scale(12)}px; font-size: {scale(13)}px; color: #334155; line-height: 1.45;"
        )
        self.txt_trainer_description.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        info_main_layout.addWidget(self.txt_trainer_description, 1)

        info_outer_layout.addWidget(self.info_content_widget)
        layout.addWidget(self.grp_trainer_details)

        # Gefahrenzone (Scannable 2-Column Row)
        g_danger = QGroupBox(tr_widget("settings.danger_title", "⚠️ Gefahrenzone"))
        v_danger = QVBoxLayout(g_danger)
        v_danger.setSpacing(0)

        self.btn_reset_trainer_progress = QPushButton(tr_widget("settings.danger_btn", "🗑️ Trainingsfortschritt zurücksetzen"))
        self.btn_reset_trainer_progress.setProperty("class", "Danger")
        self.btn_reset_trainer_progress.clicked.connect(self.reset_trainer_repo_progress)
        self.btn_reset = self.btn_reset_trainer_progress

        v_danger.addWidget(self._make_hairline_row(
            tr_ui("settings.danger_row_title", "Trainingsfortschritt zurücksetzen:"),
            tr_ui("settings.danger_desc", "Das Zurücksetzen löscht deinen gesamten Trainingsfortschritt für dieses Repertoire."),
            self.btn_reset_trainer_progress,
            is_last=True
        ))
        layout.addWidget(g_danger)

        # Initial-Auswahl: Aktives Repertoire oder None
        active_repo = None
        if self.main_window and hasattr(self.main_window, 'repertoire_manager'):
            active_repo = getattr(self.main_window.repertoire_manager, 'active_repertoire_name', None)
        if active_repo:
            self.on_trainer_repo_selected(active_repo)
        else:
            self.on_trainer_repo_selected(None)

        layout.addStretch()

    def refresh_trainer_repertoire_cards(self):
        if hasattr(self, "page_trainer_repos") and not self._is_page_built(self.page_trainer_repos):
            self._ensure_page_built(self.page_trainer_repos)
            return
        try:
            repos = RepertoireService().get_all_repertoires()
        except OSError:
            repos = []
        active_repos = []
        inactive_repos = []
        tm = getattr(self.main_window, 'training_manager', None)
        if tm is not None and hasattr(tm, '_get_all_user_settings_map'):
            try:
                tm._all_user_settings_cache = None
                tm._get_all_user_settings_map()
            except Exception:
                pass
        visibility_map = {}
        for r_name in repos:
            is_active = tm.is_repo_visible(r_name) if (tm and hasattr(tm, 'is_repo_visible')) else True
            visibility_map[r_name] = is_active
            if is_active:
                active_repos.append(r_name)
            else:
                inactive_repos.append(r_name)
                
        sorted_repos = sorted(active_repos) + sorted(inactive_repos)

        # Check if existing cards can be reused in-place (even when order changes after toggle)
        existing_cards_map: Dict[str, RepertoireConfigCard] = {}
        existing_names = []
        for i in range(self.trainer_cards_layout.count()):
            it = self.trainer_cards_layout.itemAt(i)
            if it and it.widget() and isinstance(it.widget(), RepertoireConfigCard):
                w = it.widget()
                existing_cards_map[w.repo_name] = w
                existing_names.append(w.repo_name)

        if existing_names == sorted_repos:
            # Exact order match! Update state in-place without layout changes
            for card in existing_cards_map.values():
                self._sync_trainer_card_state(card, visibility_map.get(card.repo_name, True))
            self.trainer_cards_layout.invalidate()
            self.trainer_cards_container.updateGeometry()
            return

        self.trainer_cards_container.setUpdatesEnabled(False)
        try:
            if existing_cards_map and set(existing_names) == set(sorted_repos):
                # Same set of repos, just reordered (e.g. after toggling active/inactive)
                for card in existing_cards_map.values():
                    self.trainer_cards_layout.removeWidget(card)
                cols = getattr(self, '_current_cols', 3)
                for idx, r_name in enumerate(sorted_repos):
                    card = existing_cards_map[r_name]
                    self._sync_trainer_card_state(card, visibility_map.get(r_name, True))
                    self.trainer_cards_layout.addWidget(card, idx // cols, idx % cols, Qt.AlignmentFlag.AlignTop)
                self.trainer_cards_layout.invalidate()
                self.trainer_cards_container.updateGeometry()
                return

            while self.trainer_cards_layout.count():
                item = self.trainer_cards_layout.takeAt(0)
                if item.widget(): item.widget().deleteLater()

            # Compute column count upfront based on viewport width
            width = self.scroll_trainer_cards.viewport().width() if 'scroll_trainer_cards' in self.__dict__ else 0
            card_min_width = scale(250)
            spacing = scale(8)
            margins = self.trainer_cards_layout.contentsMargins()
            avail_width = width - (margins.left() + margins.right()) - scale(8)
            cols = max(1, avail_width // (card_min_width + spacing)) if width > 10 else 3
            self._current_cols = cols

            for c in range(max(cols, 10)):
                self.trainer_cards_layout.setColumnStretch(c, 1 if c < cols else 0)

            for idx, r_name in enumerate(sorted_repos):
                is_active = visibility_map.get(r_name, True)
                card = RepertoireConfigCard(r_name, is_active, self)
                card.clicked.connect(lambda n=r_name: self.on_trainer_repo_selected(n))
                r = idx // cols
                c = idx % cols
                self.trainer_cards_layout.addWidget(card, r, c, Qt.AlignmentFlag.AlignTop)
        finally:
            self.trainer_cards_container.setUpdatesEnabled(True)

    def _sync_trainer_card_state(self, card: RepertoireConfigCard, is_active: bool):
        if card.is_active != is_active:
            card.is_active = is_active
            card.btn_toggle.blockSignals(True)
            card.btn_toggle.setChecked(is_active)
            card.btn_toggle.blockSignals(False)
            card.lbl_elo.setVisible(is_active)
            card.combo_level.setVisible(is_active)
            card.combo_lang.setVisible(is_active)
            if is_active:
                if hasattr(card, "ensure_meta_loaded") and not getattr(card, "_meta_loaded", True):
                    card.ensure_meta_loaded()
                else:
                    card.populate_levels()
                    card.populate_comment_languages()
                    card.populate_priority_elos()
            card._apply_prio_elo_visibility()
            card._apply_active_card_height()
            card._last_title_font_key = None
            card.adjust_title_font()
        elif is_active:
            if hasattr(card, "ensure_meta_loaded") and not getattr(card, "_meta_loaded", True):
                card.ensure_meta_loaded()
            else:
                # Refresh Elo list in-place in case a new Elo was imported while the dialog stayed open
                card.populate_priority_elos()
            card._apply_prio_elo_visibility()
            card._apply_active_card_height()
        card.update_style()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Resize:
            scroll_tc = self.__dict__.get("scroll_trainer_cards")
            if scroll_tc is not None and obj == scroll_tc.viewport():
                if not getattr(self, "_trainer_cards_rearrange_pending", False):
                    self._trainer_cards_rearrange_pending = True
                    QTimer.singleShot(0, self._run_deferred_trainer_cards_rearrange)
            elif obj == self.__dict__.get("levels_container"):
                if not getattr(self, "_levels_rearrange_pending", False):
                    self._levels_rearrange_pending = True
                    QTimer.singleShot(0, self._run_deferred_levels_rearrange)
        return False

    def _run_deferred_trainer_cards_rearrange(self):
        self._trainer_cards_rearrange_pending = False
        if not sip.isdeleted(self):
            self.rearrange_trainer_cards_grid()

    def _run_deferred_levels_rearrange(self):
        self._levels_rearrange_pending = False
        if not sip.isdeleted(self):
            self.rearrange_levels_grid()

    def rearrange_trainer_cards_grid(self):
        if getattr(self, "_rearranging_trainer_cards", False):
            return
        if "scroll_trainer_cards" not in self.__dict__ or "trainer_cards_layout" not in self.__dict__:
            return

        # Use outer scroll area width minus fixed scrollbar allowance so column count
        # cannot oscillate when the vertical scrollbar toggles visibility.
        outer_w = self.scroll_trainer_cards.width()
        width = outer_w - scale(18) if outer_w > scale(30) else self.scroll_trainer_cards.viewport().width()
        if width <= 10:
            return

        card_min_width = scale(250)
        spacing = scale(8)
        margins = self.trainer_cards_layout.contentsMargins()
        avail_width = width - (margins.left() + margins.right()) - scale(8)

        cols = max(1, avail_width // (card_min_width + spacing))

        if hasattr(self, "_current_cols") and self._current_cols == cols:
            return
        self._current_cols = cols

        self._rearranging_trainer_cards = True
        try:
            cards = []
            for i in range(self.trainer_cards_layout.count()):
                item = self.trainer_cards_layout.itemAt(i)
                if item and item.widget():
                    cards.append(item.widget())

            for card in cards:
                self.trainer_cards_layout.removeWidget(card)

            for c in range(max(cols, 10)):
                self.trainer_cards_layout.setColumnStretch(c, 1 if c < cols else 0)

            for idx, card in enumerate(cards):
                r = idx // cols
                c = idx % cols
                self.trainer_cards_layout.addWidget(card, r, c, Qt.AlignmentFlag.AlignTop)
        finally:
            self._rearranging_trainer_cards = False

    def rearrange_levels_grid(self):
        if getattr(self, "_rearranging_levels", False):
            return
        if not hasattr(self, "level_pills") or not self.level_pills or "levels_layout" not in self.__dict__:
            return
        container = self.__dict__.get("levels_container")
        cur_w = container.width() if container is not None else 0
        if getattr(self, "_last_levels_container_w", None) == cur_w:
            return
        self._last_levels_container_w = cur_w
        self._rearranging_levels = True
        try:
            for pill in self.level_pills:
                self.levels_layout.removeWidget(pill)
            for pill in self.level_pills:
                self.levels_layout.addWidget(pill)
        finally:
            self._rearranging_levels = False

    def start_loading_animation(self):
        if not getattr(self, 'loading_timer', None):
            self.loading_timer = QTimer(self)
            self.loading_timer.timeout.connect(self.update_loading_dots)
        self.loading_timer.start(500)
        self.loading_dots = 0

    def _check_stop_loading_timer(self):
        trainer_running = getattr(self, 'stats_loader', None) and self.stats_loader.isRunning()
        creator_running = getattr(self, 'creator_stats_loader', None) and self.creator_stats_loader.isRunning()
        maintenance_running = getattr(self, 'stats_worker', None) and self.stats_worker.isRunning()
        m_thread_running = getattr(self, 'm_thread', None) and self.m_thread.isRunning()
        if not trainer_running and not creator_running and not maintenance_running and not m_thread_running:
            if hasattr(self, 'loading_timer') and self.loading_timer:
                try: self.loading_timer.stop()
                except Exception: pass

    def update_loading_dots(self):
        self.loading_dots = (getattr(self, 'loading_dots', 0) + 1) % 4
        dots = "." * self.loading_dots
        text = f"Laden{dots}"
        
        d = self.__dict__
        labels = [d.get('lbl_db_info'), d.get('lbl_levels'),
                  d.get('lbl_cr_ana_status'), d.get('lbl_cr_db_cov'),
                  d.get('lbl_cr_comment_stats')]
        for lbl in labels:
            if lbl and not sip.isdeleted(lbl) and "Laden" in lbl.text():
                lbl.setText(text)

        lbl_m_ov = d.get('lbl_m_overall')
        if lbl_m_ov and not sip.isdeleted(lbl_m_ov):
            cur = lbl_m_ov.text()
            if "Wartung wird gestoppt" in cur:
                lbl_m_ov.setText(f"Wartung wird gestoppt{dots}")

        m_tbl = d.get('main_table')
        if m_tbl and not sip.isdeleted(m_tbl):
            for r in range(m_tbl.rowCount()):
                it_elo = m_tbl.item(r, 2)
                if it_elo and "Laden" in it_elo.text():
                    it_elo.setText(text)

                cell_a = self._get_row_dual_cell(r, 3)
                if cell_a and not sip.isdeleted(cell_a):
                    if not cell_a.label.isHidden() and "Laden" in cell_a.label.text():
                        cell_a.update_loading_text(text)
                    elif not cell_a.progress_bar.isHidden():
                        cell_a.update_heartbeat(dots)

                cell_c = self._get_row_dual_cell(r, 4)
                if cell_c and not sip.isdeleted(cell_c):
                    if not cell_c.label.isHidden() and "Laden" in cell_c.label.text():
                        cell_c.update_loading_text(text)
                    elif not cell_c.progress_bar.isHidden():
                        cell_c.update_heartbeat(dots)

    def _cancel_worker_async(self, attr_name: str):
        """Disconnects and interrupts a background QThread without blocking the GUI thread."""
        worker = getattr(self, attr_name, None)
        if not worker:
            return
        setattr(self, attr_name, None)
        try:
            worker.stats_ready.disconnect()
        except Exception:
            pass
        if worker.isRunning():
            worker.requestInterruption()
            if worker not in _detached_threads_keepalive:
                _detached_threads_keepalive.append(worker)
                worker.finished.connect(
                    lambda obj=worker: _detached_threads_keepalive.remove(obj) if obj in _detached_threads_keepalive else None
                )

    def on_trainer_repo_selected(self, repo_name):
        if hasattr(self, "page_trainer_repos") and not self._is_page_built(self.page_trainer_repos):
            self._ensure_page_built(self.page_trainer_repos)
        self.selected_trainer_repo = repo_name
        self.selected_repo = repo_name
        if not repo_name:
            if hasattr(self, 'info_empty_widget'): self.info_empty_widget.show()
            if hasattr(self, 'info_content_widget'): self.info_content_widget.hide()
            if hasattr(self, 'btn_reset'): self.btn_reset.setEnabled(False)
            self.update_trainer_card_selection_highlights()
            return

        if hasattr(self, 'info_empty_widget'): self.info_empty_widget.hide()
        if hasattr(self, 'info_content_widget'): self.info_content_widget.show()
        if hasattr(self, 'btn_reset'): self.btn_reset.setEnabled(True)
        self.update_trainer_card_selection_highlights()

        # Stop existing loader asynchronously without blocking GUI thread
        self._cancel_worker_async("stats_loader")

        # Fast Load metadata via direct sqlite query without heavy DatabaseManager overhead
        meta = get_repertoire_meta_fast(repo_name)
        display_name = meta.get('name', repo_name) or repo_name
        color = meta.get('color', 'w') or 'w'
        description = meta.get('description', '') or ''

        if hasattr(self, 'lbl_trainer_repo_name'):
            self.lbl_trainer_repo_name.setText(display_name)
        if hasattr(self, 'lbl_name'):
            self.lbl_name.setText(display_name)

        if hasattr(self, 'lbl_comment_stats'):
            self.lbl_comment_stats.setText(tr_ui("settings.comments_format", "💬 Kommentare: {stats}", stats=tr_ui("settings.loading_text", "Laden...")))
        
        if hasattr(self, 'lbl_color'):
            if color == 'w':
                self.lbl_color.setText(tr_ui("settings.repo_color_white", "Weiß ♙"))
            else:
                self.lbl_color.setText(tr_ui("settings.repo_color_black", "Schwarz ♟️"))
            self.lbl_color.setStyleSheet(
                f"padding: {scale(4)}px {scale(8)}px; border-radius: {scale(10)}px; background: white; color: #0f172a; font-size: {scale(11)}px; font-weight: bold; border: 1px solid #e2e8f0;"
            )
            
        if hasattr(self, 'txt_trainer_description'):
            self.txt_trainer_description.setPlainText(description)
        if hasattr(self, 'lbl_db_info'):
            self.lbl_db_info.setText(tr_ui("settings.db_loading", "📚 Datenbank: Laden..."))

        # Load cover image (cached)
        from opening_fenix.core.paths import get_repertoire_cover_path
        if hasattr(self, 'lbl_info_cover'):
            cover_path = get_repertoire_cover_path(repo_name)
            pix = get_cached_scaled_pixmap(cover_path, scale(180), scale(180))
            self.lbl_info_cover.setPixmap(pix)
            self.lbl_info_cover.setStyleSheet("border: 1px solid #e2e8f0; border-radius: 8px; background: white;")

        # Clear levels and set loading
        self.level_pills = []
        if hasattr(self, 'levels_layout'):
            while self.levels_layout.count():
                item = self.levels_layout.takeAt(0)
                if item.widget(): item.widget().deleteLater()
            self.lbl_levels = QLabel(tr_ui("settings.loading_text", "Laden..."))
            self.lbl_levels.setStyleSheet(f"color: #64748b; font-size: {scale(12)}px;")
            self.levels_layout.addWidget(self.lbl_levels)

        # Start animation and worker
        self.start_loading_animation()
        self.stats_loader = TrainerRepoStatsWorker(self.main_window, repo_name)
        self.stats_loader.stats_ready.connect(self.on_trainer_stats_loaded)
        self.stats_loader.start()

    def on_trainer_stats_loaded(self, info):
        if sip.isdeleted(self): return
        self._check_stop_loading_timer()
        
        # Update name if available
        if "name" in info and hasattr(self, 'lbl_trainer_repo_name'):
            disp_name = info.get("name") or self.selected_trainer_repo
            self.lbl_trainer_repo_name.setText(disp_name)
            if hasattr(self, 'lbl_name'):
                self.lbl_name.setText(disp_name)

        # Update color if available
        if "color" in info and hasattr(self, 'lbl_color'):
            color = info.get("color", "w") or "w"
            if color == 'w':
                self.lbl_color.setText(tr_ui("settings.repo_color_white", "Weiß ♙"))
            else:
                self.lbl_color.setText(tr_ui("settings.repo_color_black", "Schwarz ♟️"))
            self.lbl_color.setStyleSheet(
                f"padding: {scale(4)}px {scale(8)}px; border-radius: {scale(10)}px; background: white; color: #0f172a; font-size: {scale(11)}px; font-weight: bold; border: 1px solid #e2e8f0;"
            )

        # Update description if loaded
        if "description" in info and hasattr(self, 'txt_trainer_description'):
            desc = info.get("description", "") or ""
            self.txt_trainer_description.setPlainText(desc)

        # Update Database Elo rating info
        elo_cat = info.get("elo", "-")
        rating_info = get_elo_display(elo_cat)
        if hasattr(self, 'lbl_db_info'):
            self.lbl_db_info.setText(tr_ui("settings.db_info_format", "📚 Datenbank: {rating_info}", rating_info=rating_info))

        # Update Comment stats if loaded
        if "comment_stats" in info and hasattr(self, 'lbl_comment_stats'):
            comment_stats_str = info["comment_stats"]
            if not comment_stats_str or comment_stats_str in ("Keine Kommentare", "No comments", tr_ui("settings.no_comments", "Keine Kommentare"), tr_ui("repo_settings.no_comments", "Keine Kommentare")):
                stats_display = tr_ui("settings.no_comments", "Keine Kommentare")
            else:
                stats_display = comment_stats_str
            self.lbl_comment_stats.setText(tr_ui("settings.comments_format", "💬 Kommentare: {stats}", stats=stats_display))
        
        # Clear and build levels list as a single combined pill container
        self.level_pills = []
        if hasattr(self, 'levels_layout'):
            while self.levels_layout.count():
                item = self.levels_layout.takeAt(0)
                if item.widget(): item.widget().deleteLater()
                
            lvl_details = info.get("level_details", [])
            if not lvl_details:
                lbl = QLabel("-")
                lbl.setStyleSheet(f"color: #64748b; font-size: {scale(13)}px;")
                self.levels_layout.addWidget(lbl)
            else:
                single_levels_pill = QFrame()
                single_levels_pill.setStyleSheet(f"background: #f8fafc; border: 1px solid #e2e8f0; border-radius: {scale(10)}px;")
                p_lay = QVBoxLayout(single_levels_pill)
                p_lay.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
                p_lay.setContentsMargins(scale(10), scale(8), scale(10), scale(8))
                p_lay.setSpacing(scale(6))

                for ld in lvl_details:
                    moves_val = ld.get('moves')
                    if moves_val is None:
                        moves_val = 0
                    from opening_fenix.core.translation import translator
                    if translator.current_lang == "en":
                        moves_formatted = f"{moves_val:,}"
                    else:
                        moves_formatted = f"{moves_val:,}".replace(",", ".")
                    p_lbl = QLabel(tr_ui("settings.level_pill_format", "Lvl {order}: {name} ({target_elo} Elo) - {moves} Züge", order=ld['order'], name=ld['name'], target_elo=ld['target_elo'], moves=moves_formatted))
                    p_lbl.setStyleSheet(f"color: #334155; font-size: {scale(11)}px; font-weight: 700; background: transparent; border: none;")
                    p_lbl.setWordWrap(True)
                    p_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    p_lay.addWidget(p_lbl)

                self.level_pills = [single_levels_pill]
                self.rearrange_levels_grid()

    def update_trainer_card_selection_highlights(self):
        if not hasattr(self, 'trainer_cards_layout'):
            return
        for i in range(self.trainer_cards_layout.count()):
            it = self.trainer_cards_layout.itemAt(i)
            if it and it.widget() and hasattr(it.widget(), 'update_style'):
                it.widget().update_style()

    def reset_trainer_repo_progress(self):
        if not getattr(self, 'selected_trainer_repo', None):
            return
        if QMessageBox.warning(
            self, tr_ui("settings.reset_title", "Fortschritt zurücksetzen"),
            tr_ui("settings.reset_confirm", "Trainingsfortschritt für '{repo_name}' wirklich löschen?\n\nDies kann nicht rückgängig gemacht werden.", repo_name=self.selected_trainer_repo),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        ) == QMessageBox.StandardButton.Yes:
            if self.main_window and hasattr(self.main_window, 'training_manager'):
                original_repo = getattr(self.main_window.repertoire_manager, 'active_repertoire_name', None) if hasattr(self.main_window, 'repertoire_manager') else None
                if hasattr(self.main_window, 'repertoire_manager') and hasattr(self.main_window.repertoire_manager, 'set_active_repertoire'):
                    self.main_window.repertoire_manager.set_active_repertoire(self.selected_trainer_repo)
                self.main_window.training_manager.reset_repertoire_progress()
                if original_repo and original_repo != self.selected_trainer_repo and hasattr(self.main_window, 'repertoire_manager') and hasattr(self.main_window.repertoire_manager, 'set_active_repertoire'):
                    self.main_window.repertoire_manager.set_active_repertoire(original_repo)
                if hasattr(self.main_window, 'refresh_repertoire_buttons'):
                    self.main_window.refresh_repertoire_buttons()
                if hasattr(self.main_window, '_do_update_stats_display'):
                    self.main_window._do_update_stats_display()
            QMessageBox.information(
                self,
                tr_ui("settings.reset_title", "Reset Progress"),
                tr_ui("settings.msg_training_progress_reset", "Training progress reset successfully."),
            )

    # ─── PAGE 3.2: Training Behavior (Trainer) ──────────────────────────────

    def init_page_trainer_behavior(self, page):
        from opening_fenix.core.services.training_service import DEFAULT_BOX_INTERVALS
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(18))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("settings.nav_trainer_behavior", "🎯 Trainingsverhalten"),
            tr_ui("settings.trainer_behavior_page_sub", "Konfiguriere Leitner Spaced-Repetition Intervalle, Alternativ-Zug-Wertung und Sitzungs-Limits."),
            badge_text=tr_ui("settings.badge_trainer_srs", "🎯 Trainer · SRS"),
            help_topic_id="srs_leitner",
        ))

        # 1. Spaced Repetition Intervals Card
        g_intervals = QGroupBox(tr_widget("settings.intervals_title", "⏳ Wiederholungsintervalle (Spaced Repetition)"))
        v_intervals = QVBoxLayout(g_intervals)
        v_intervals.setSpacing(scale(10))

        self.combo_interval_preset = NoWheelComboBox()
        self.combo_interval_preset.setMinimumWidth(scale(240))
        self.combo_interval_preset.addItem(tr_ui("settings.preset_standard", "Standard (Leitner 7-Box)"), "standard")
        self.combo_interval_preset.addItem(tr_ui("settings.preset_relaxed", "Relaxed (Langzeit)"), "relaxed")
        self.combo_interval_preset.addItem(tr_ui("settings.preset_custom", "Benutzerdefiniert"), "custom")
        curr_pr = self.get_setting("interval_preset", "standard")
        idx_pr = self.combo_interval_preset.findData(curr_pr)
        if idx_pr >= 0: self.combo_interval_preset.setCurrentIndex(idx_pr)

        v_intervals.addWidget(self._make_hairline_row(
            tr_ui("settings.preset_label", "Intervall-Vorlage:"),
            tr_ui("settings.preset_sub", "Bestimmt die Wartezeit pro Leitner-Box (1–7) nach einer richtigen Antwort."),
            self.combo_interval_preset
        ))

        # Custom boxes in clean 2-column pill grid
        self.box_spinboxes = {}
        self.box_unit_combos = {}
        custom_saved = self.get_setting("custom_intervals", {})

        g_boxes = QFrame()
        g_boxes.setStyleSheet(f"""
            QFrame {{
                background-color: #f8fafc;
                border: 1px solid #e2e8f0;
                border-radius: {scale(8)}px;
                padding: {scale(8)}px;
            }}
        """)
        grid_boxes = QGridLayout(g_boxes)
        grid_boxes.setSpacing(scale(10))

        unit_labels = {
            "minutes": tr_ui("common.unit_minutes", "Minuten"),
            "hours": tr_ui("common.unit_hours", "Stunden"),
            "days": tr_ui("common.unit_days", "Tage"),
            "months": tr_ui("common.unit_months", "Monate")
        }
        spin_font = QFont(self.font())
        spin_font.setPixelSize(max(12, scale(13)))
        spin_fm = QFontMetrics(spin_font)
        box_spin_w = max(92, scale(96), spin_fm.horizontalAdvance("9999") + max(48, scale(52)))
        max_unit_w = max(spin_fm.horizontalAdvance(lbl) for lbl in unit_labels.values())
        unit_combo_w = max(scale(136), max_unit_w + scale(54))
        for box_num in range(1, 8):
            row = (box_num - 1) // 2
            col_offset = ((box_num - 1) % 2) * 3
            lbl_box = QLabel(f"📦 Box {box_num}:")
            lbl_box.setStyleSheet(f"font-weight: 700; color: #0f172a; font-size: {scale(12)}px; border: none; background: transparent;")
            spin_val = NoWheelSpinBox(); spin_val.setRange(1, 999); spin_val.setFixedWidth(box_spin_w)
            combo_unit = NoWheelComboBox()
            for uk, uv in unit_labels.items(): combo_unit.addItem(uv, uk)
            combo_unit.setFixedWidth(unit_combo_w)

            b_data = custom_saved.get(str(box_num)) or custom_saved.get(box_num)
            if isinstance(b_data, dict): v, u = int(b_data.get("value", 1)), b_data.get("unit", "days")
            else: v, u = DEFAULT_BOX_INTERVALS["standard"].get(box_num, (1, "days"))
            spin_val.setValue(v)
            idx_u = combo_unit.findData(u)
            if idx_u >= 0: combo_unit.setCurrentIndex(idx_u)

            spin_val.valueChanged.connect(self.on_custom_intervals_changed)
            combo_unit.currentIndexChanged.connect(self.on_custom_intervals_changed)
            self.box_spinboxes[box_num] = spin_val
            self.box_unit_combos[box_num] = combo_unit

            self._update_box_unit_labels(box_num)
            spin_val.valueChanged.connect(lambda _v, bn=box_num: self._update_box_unit_labels(bn))

            grid_boxes.addWidget(lbl_box, row, col_offset)
            grid_boxes.addWidget(spin_val, row, col_offset + 1)
            grid_boxes.addWidget(combo_unit, row, col_offset + 2)

        v_intervals.addWidget(g_boxes)
        self.combo_interval_preset.currentIndexChanged.connect(self.on_interval_preset_changed)
        self.update_interval_inputs_state()
        layout.addWidget(g_intervals)

        # 2. Alternative Good Moves & Queue Priority Card
        g_alt = QGroupBox(tr_widget("settings.alt_moves_title", "🔀 Alternative Züge & Priorität"))
        v_alt = QVBoxLayout(g_alt)
        v_alt.setSpacing(0)

        self.combo_alt_policy = NoWheelComboBox()
        self.combo_alt_policy.setMinimumWidth(scale(260))
        self.combo_alt_policy.addItem(tr_ui("settings.alt_no_penalty", "Keine Auswirkung [Empfohlen]"), "no_penalty")
        self.combo_alt_policy.addItem(tr_ui("settings.alt_keep_box", "Box nicht erhöhen"), "keep_box")
        self.combo_alt_policy.addItem(tr_ui("settings.alt_mistake", "Als Fehler werten (Zurück auf Box 1)"), "mistake")
        curr_alt = self.get_setting("alternate_move_policy", "no_penalty")
        idx_a = self.combo_alt_policy.findData(curr_alt)
        if idx_a >= 0: self.combo_alt_policy.setCurrentIndex(idx_a)
        self.combo_alt_policy.currentIndexChanged.connect(lambda: self.set_setting("alternate_move_policy", self.combo_alt_policy.currentData()))
        v_alt.addWidget(self._make_hairline_row(
            tr_ui("settings.alt_moves_label", "Verhalten bei alternativen Zügen:"),
            tr_ui("settings.alt_moves_sub", "Wie objektiv gute Züge außerhalb deines Haupt-Repertoires gewertet werden."),
            self.combo_alt_policy
        ))

        self.combo_prio_order = NoWheelComboBox()
        self.combo_prio_order.setMinimumWidth(scale(260))
        self.combo_prio_order.addItem(tr_ui("settings.prio_priority_first", "Repertoire-Priorität zuerst"), "priority_first")
        self.combo_prio_order.addItem(tr_ui("settings.prio_box_first", "Niedrigste Box zuerst"), "box_first")
        curr_prio = self.get_setting("queue_priority_order", "priority_first")
        idx_p = self.combo_prio_order.findData(curr_prio)
        if idx_p >= 0: self.combo_prio_order.setCurrentIndex(idx_p)
        self.combo_prio_order.currentIndexChanged.connect(lambda: self.set_setting("queue_priority_order", self.combo_prio_order.currentData()))
        v_alt.addWidget(self._make_hairline_row(
            tr_ui("settings.prio_order_label", "Testkarten-Reihenfolge:"),
            tr_ui("settings.prio_order_sub", "Sortierung fälliger Stellungen nach Partie-Wahrscheinlichkeit oder Leitner-Box."),
            self.combo_prio_order,
            is_last=True
        ))
        layout.addWidget(g_alt)

        # 3. Limits & Auto-advance Card
        g_limits = QGroupBox(tr_widget("settings.limits_title", "🛑 Tages-Limits & Ablauf"))
        v_limits = QVBoxLayout(g_limits)
        v_limits.setSpacing(0)

        self.spin_max_new = NoWheelSpinBox()
        self.spin_max_new.setRange(0, 500)
        self.spin_max_new.setMinimumWidth(scale(140))
        self.spin_max_new.setSpecialValueText(tr_ui("settings.unlimited", "Unbegrenzt"))
        self.spin_max_new.setValue(int(self.get_setting("max_new_cards_per_day", 0)))
        self.spin_max_new.valueChanged.connect(lambda v: self.set_setting("max_new_cards_per_day", v))
        v_limits.addWidget(self._make_hairline_row(
            tr_ui("settings.max_new_label", "Max. neue Züge pro Tag:"),
            tr_ui("settings.max_new_sub", "Obergrenze für neu gelernte Stellungen pro Kalendertag (0 = Unbegrenzt)."),
            self.spin_max_new
        ))

        self.spin_max_reviews = NoWheelSpinBox()
        self.spin_max_reviews.setRange(0, 500)
        self.spin_max_reviews.setMinimumWidth(scale(140))
        self.spin_max_reviews.setSpecialValueText(tr_ui("settings.unlimited", "Unbegrenzt"))
        self.spin_max_reviews.setValue(int(self.get_setting("max_reviews_per_session", 0)))
        self.spin_max_reviews.valueChanged.connect(lambda v: self.set_setting("max_reviews_per_session", v))
        v_limits.addWidget(self._make_hairline_row(
            tr_ui("settings.max_reviews_label", "Max. Wiederholungen pro Session:"),
            tr_ui("settings.max_reviews_sub", "Maximale Anzahl fälliger Wiederholungen pro Trainingssitzung (0 = Unbegrenzt)."),
            self.spin_max_reviews
        ))

        self.chk_limit_after_var = QCheckBox(tr_widget("settings.chk_limit_after_var", "Limits erst nach Abschluss der aktuellen Variante anwenden"))
        chk_val = self.get_setting("enforce_limit_after_variation", True)
        self.chk_limit_after_var.setChecked(bool(chk_val))
        self.chk_limit_after_var.toggled.connect(lambda c: self.set_setting("enforce_limit_after_variation", c))
        v_limits.addWidget(self._make_hairline_row(
            tr_ui("settings.limit_after_var_title", "Varianten immer vollständig beenden:"),
            tr_ui("settings.limit_after_var_sub", "Verhindert das Abbrechen mitten in einer laufenden Zugfolge bei Erreichen des Limits."),
            self.chk_limit_after_var
        ))

        self.spin_delay = NoWheelSpinBox()
        self.spin_delay.setRange(0, 2000)
        self.spin_delay.setSingleStep(50)
        self.spin_delay.setSuffix(" ms")
        self.spin_delay.setMinimumWidth(scale(140))
        self.spin_delay.setValue(int(self.get_setting("auto_delay", 0)))
        self.spin_delay.valueChanged.connect(lambda v: self.set_setting("auto_delay", v))
        v_limits.addWidget(self._make_hairline_row(
            tr_ui("settings.auto_delay", "Verzögerung Auto-Weiter:"),
            tr_ui("settings.auto_delay_sub", "Kurze Pause vor dem nächsten Zug nach einer korrekten Antwort."),
            self.spin_delay,
            is_last=True
        ))

        layout.addWidget(g_limits)

        # 4. Lead-up Animation Card
        g_leadup = QGroupBox(tr_widget("settings.leadup_title", "\u23ed\ufe0f Lead-up Animation (Varianten-Intro)"))
        v_leadup = QVBoxLayout(g_leadup)
        v_leadup.setSpacing(0)

        self.combo_leadup_mode = NoWheelComboBox()
        self.combo_leadup_mode.setMinimumWidth(scale(260))
        self.combo_leadup_mode.addItem(tr_ui("settings.leadup_mode_off", "Aus (Immer ab Zug 1)"), "off")
        self.combo_leadup_mode.addItem(tr_ui("settings.leadup_mode_leitner", "Nach Leitner-Box der Hinf\u00fchrung"), "leitner_box")
        self.combo_leadup_mode.addItem(tr_ui("settings.leadup_mode_once", "Einmal pro aktiver Session"), "once_per_session")
        self.combo_leadup_mode.addItem(tr_ui("settings.leadup_mode_session_count", "Nach N-mal pro aktiver Session"), "session_count")
        self.combo_leadup_mode.addItem(tr_ui("settings.leadup_mode_always", "Immer am Varianten-Start beginnen"), "always")
        curr_l_mode = self.get_setting("leadup_skip_mode", "leitner_box")
        idx_lm = self.combo_leadup_mode.findData(curr_l_mode)
        if idx_lm >= 0: self.combo_leadup_mode.setCurrentIndex(idx_lm)
        self.combo_leadup_mode.currentIndexChanged.connect(self._on_leadup_mode_changed)
        v_leadup.addWidget(self._make_hairline_row(
            tr_ui("settings.leadup_mode_label", "Intro \u00fcberspringen (Wiederholung):"),
            tr_ui("settings.leadup_mode_sub", "Wann die Z\u00fcge bis zum Start der Variante \u00fcbersprungen werden."),
            self.combo_leadup_mode
        ))

        self.spin_leadup_box = NoWheelSpinBox()
        self.spin_leadup_box.setRange(1, 7)
        self.spin_leadup_box.setMinimumWidth(scale(140))
        self.spin_leadup_box.setValue(int(self.get_setting("leadup_target_box", 3)))
        self.spin_leadup_box.valueChanged.connect(lambda v: self.set_setting("leadup_target_box", v))
        v_leadup.addWidget(self._make_hairline_row(
            tr_ui("settings.leadup_box_label", "Ziel-Leitner-Box:"),
            tr_ui("settings.leadup_box_sub", "Mindest-Box aller eigenen Z\u00fcge vor der Variante, um das Intro zu \u00fcberspringen."),
            self.spin_leadup_box
        ))

        self.spin_leadup_session_limit = NoWheelSpinBox()
        self.spin_leadup_session_limit.setRange(1, 20)
        self.spin_leadup_session_limit.setMinimumWidth(scale(140))
        self.spin_leadup_session_limit.setValue(int(self.get_setting("leadup_session_limit", 3)))
        self.spin_leadup_session_limit.valueChanged.connect(lambda v: self.set_setting("leadup_session_limit", v))
        v_leadup.addWidget(self._make_hairline_row(
            tr_ui("settings.leadup_session_limit_label", "Session-Intro-Limit:"),
            tr_ui("settings.leadup_session_limit_sub", "Wie oft das Intro pro Variante in einer Session gezeigt wird, bevor es \u00fcbersprungen wird."),
            self.spin_leadup_session_limit
        ))

        self.chk_leadup_once_per_session = QCheckBox(tr_widget("settings.chk_leadup_once", "Intro mindestens 1\u00d7 pro Session zeigen"))
        self.chk_leadup_once_per_session.setChecked(bool(self.get_setting("leadup_show_once_per_session", True)))
        self.chk_leadup_once_per_session.toggled.connect(lambda c: self.set_setting("leadup_show_once_per_session", c))
        v_leadup.addWidget(self._make_hairline_row(
            tr_ui("settings.leadup_once_title", "Session-Auffrischung:"),
            tr_ui("settings.leadup_once_sub", "Zeigt das Intro beim ersten Erscheinen einer Variante pro Session einmal an, auch wenn es danach \u00fcbersprungen wird."),
            self.chk_leadup_once_per_session
        ))

        self.combo_leadup_new_moves = NoWheelComboBox()
        self.combo_leadup_new_moves.setMinimumWidth(scale(260))
        self.combo_leadup_new_moves.addItem(tr_ui("settings.leadup_new_always_start", "Immer ab Zug 1 abspielen"), "always_from_start")
        self.combo_leadup_new_moves.addItem(tr_ui("settings.leadup_new_follow", "Wie Wiederholungen behandeln"), "follow_review")
        self.combo_leadup_new_moves.addItem(tr_ui("settings.leadup_new_always_skip", "Immer am Varianten-Start beginnen"), "always_skip")
        curr_l_new = self.get_setting("leadup_new_moves_mode", "always_from_start")
        idx_ln = self.combo_leadup_new_moves.findData(curr_l_new)
        if idx_ln >= 0: self.combo_leadup_new_moves.setCurrentIndex(idx_ln)
        self.combo_leadup_new_moves.currentIndexChanged.connect(lambda: self.set_setting("leadup_new_moves_mode", self.combo_leadup_new_moves.currentData()))
        v_leadup.addWidget(self._make_hairline_row(
            tr_ui("settings.leadup_new_label", "Verhalten bei neuen Z\u00fcgen:"),
            tr_ui("settings.leadup_new_sub", "Wie die Hinf\u00fchrung beim erstmaligen Lernen neuer Z\u00fcge animiert wird."),
            self.combo_leadup_new_moves
        ))

        self.combo_leadup_style = NoWheelComboBox()
        self.combo_leadup_style.setMinimumWidth(scale(260))
        self.combo_leadup_style.addItem(tr_ui("settings.leadup_style_instant", "Sofort-Sprung zum Varianten-Start"), "instant")
        self.combo_leadup_style.addItem(tr_ui("settings.leadup_style_turbo", "Turbo-Animation (Schnelldurchlauf)"), "turbo")
        curr_l_style = self.get_setting("leadup_skip_style", "instant")
        idx_ls = self.combo_leadup_style.findData(curr_l_style)
        if idx_ls >= 0: self.combo_leadup_style.setCurrentIndex(idx_ls)
        self.combo_leadup_style.currentIndexChanged.connect(lambda: self.set_setting("leadup_skip_style", self.combo_leadup_style.currentData()))
        v_leadup.addWidget(self._make_hairline_row(
            tr_ui("settings.leadup_style_label", "\u00dcberspring-Stil:"),
            tr_ui("settings.leadup_style_sub", "Ob direkt zur Variante gesprungen oder die Hinf\u00fchrung im Zeitraffer abgespielt wird."),
            self.combo_leadup_style,
            is_last=True
        ))

        self._update_leadup_controls_state()
        layout.addWidget(g_leadup)

        # 5. Comment Display (Auto-Collapse) Card
        from opening_fenix.gui.styles import COLORS

        g_comments = QGroupBox(tr_widget("settings.comment_collapse_title", "💬 Kommentar-Anzeige (Automatisches Einklappen)"))
        v_comments = QVBoxLayout(g_comments)
        v_comments.setSpacing(0)

        lbl_collapse_intro = QLabel(
            tr_ui(
                "settings.comment_collapse_intro",
                "Lange Stellungskommentare (z. B. Einführungstexte am Anfang einer Eröffnung) erscheinen im Trainer oft bei jeder einzelnen Variante wieder. Hier kannst du festlegen, wann Stellungskommentare automatisch auf eine Zeile mit „...“ verkürzt werden – ein Klick darauf zeigt jederzeit wieder den ganzen Text.",
            )
        )
        lbl_collapse_intro.setWordWrap(True)
        lbl_collapse_intro.setStyleSheet(
            f"font-size: {scale(12)}px; color: {COLORS['light_text']}; background: transparent; border: none;"
        )
        v_comments.addWidget(lbl_collapse_intro)
        v_comments.addSpacing(scale(8))

        # Interactive example preview box
        example_frame = QFrame()
        example_frame.setObjectName("CommentCollapseExampleBox")
        example_frame.setStyleSheet(
            f"#CommentCollapseExampleBox {{"
            f" background-color: {COLORS['dark_beige']};"
            f" border: 1px solid {COLORS['border']};"
            f" border-radius: {scale(8)}px;"
            f"}}"
        )
        ex_layout = QVBoxLayout(example_frame)
        ex_layout.setContentsMargins(scale(12), scale(10), scale(12), scale(10))
        ex_layout.setSpacing(scale(6))

        lbl_ex_header = QLabel(
            tr_ui("settings.collapse_example_header", "💡 Beispiel im Trainer (klicke auf „...“ zum Ausprobieren):")
        )
        lbl_ex_header.setWordWrap(True)
        lbl_ex_header.setStyleSheet(
            f"font-weight: 700; font-size: {scale(12)}px; color: {COLORS['brown_text']}; background: transparent; border: none;"
        )
        ex_layout.addWidget(lbl_ex_header)

        self._collapse_example_expanded = False
        self.lbl_collapse_example_preview = QLabel()
        self.lbl_collapse_example_preview.setWordWrap(True)
        self.lbl_collapse_example_preview.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_collapse_example_preview.setOpenExternalLinks(False)
        self.lbl_collapse_example_preview.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.lbl_collapse_example_preview.setStyleSheet(
            f"font-size: {scale(12)}px; color: {COLORS['brown_text']}; background: transparent; border: none;"
        )
        self.lbl_collapse_example_preview.linkActivated.connect(lambda _link: self._toggle_collapse_example_preview())
        self._update_collapse_example_preview()
        ex_layout.addWidget(self.lbl_collapse_example_preview)

        lbl_ex_hint = QLabel(
            tr_ui(
                "settings.collapse_example_hint",
                "Tipp: Kommentare, die im Creator mit „⋯“ markiert sind, erscheinen beim ersten Mal immer komplett und klappen danach automatisch ein. Die Regeln unten gelten zusätzlich für alle übrigen Kommentare.",
            )
        )
        lbl_ex_hint.setWordWrap(True)
        lbl_ex_hint.setStyleSheet(
            f"font-size: {scale(11)}px; color: {COLORS['light_text']}; background: transparent; border: none;"
        )
        ex_layout.addWidget(lbl_ex_hint)
        v_comments.addWidget(example_frame)
        v_comments.addSpacing(scale(8))

        enable_label = tr_widget("settings.chk_collapse_enable", "Aktivieren")
        ctrl_width = scale(140)

        self.chk_collapse_before_var = QCheckBox(enable_label)
        self.chk_collapse_before_var.setMinimumWidth(ctrl_width)
        self.chk_collapse_before_var.setChecked(bool(self.get_setting("comment_collapse_before_variation_enabled", False)))
        self.chk_collapse_before_var.toggled.connect(self._on_collapse_before_var_toggled)
        v_comments.addWidget(self._make_hairline_row(
            tr_ui("settings.collapse_before_var_title", "Lange Einleitungen vor einer Variante:"),
            tr_ui(
                "settings.collapse_before_var_sub",
                "Verkürzt lange Grundlagentexte auf frühen Zügen, die noch vor dem Start der aktuellen Variante liegen. Beispiel: Du trainierst die „Vorstoßvariante“ (3. e5) – dann wird ein langer Einführungstext auf 1... c6 („Caro-Kann“) auf eine Zeile eingeklappt.",
            ),
            self.chk_collapse_before_var,
        ))

        self.spin_collapse_min_len = NoWheelSpinBox()
        self.spin_collapse_min_len.setRange(40, 1000)
        self.spin_collapse_min_len.setSingleStep(10)
        self.spin_collapse_min_len.setMinimumWidth(ctrl_width)
        self.spin_collapse_min_len.setSuffix(tr_ui("settings.collapse_min_len_suffix", " Zeichen"))
        self.spin_collapse_min_len.setValue(int(self.get_setting("comment_collapse_min_length", 150)))
        self.spin_collapse_min_len.setEnabled(self.chk_collapse_before_var.isChecked())
        self.spin_collapse_min_len.valueChanged.connect(
            lambda v: self.set_setting("comment_collapse_min_length", int(v))
        )
        v_comments.addWidget(self._make_hairline_row(
            tr_ui("settings.collapse_min_len_label", "↳ Ab wann ein Text als „lang“ gilt:"),
            tr_ui(
                "settings.collapse_min_len_sub",
                "Gilt für die Option „Lange Einleitungen“ darüber. Kurze taktische Hinweise (z. B. „Auf Da5+ achten!“) bleiben immer vollständig sichtbar.",
            ),
            self.spin_collapse_min_len,
        ))

        self.chk_collapse_ancestors = QCheckBox(enable_label)
        self.chk_collapse_ancestors.setMinimumWidth(ctrl_width)
        self.chk_collapse_ancestors.setChecked(bool(self.get_setting("comment_collapse_ancestors_enabled", False)))
        self.chk_collapse_ancestors.toggled.connect(
            lambda c: self.set_setting("comment_collapse_ancestors_enabled", bool(c))
        )
        v_comments.addWidget(self._make_hairline_row(
            tr_ui("settings.collapse_ancestors_title", "Frühere Züge im Zugverlauf:"),
            tr_ui(
                "settings.collapse_ancestors_sub",
                "Klappt alle Kommentare auf den Zügen vor dem aktuellen Trainingszug ein, damit nur der Kommentar zum gerade gespielten Zug im Fokus steht. Beispiel: Bei Zug 6 werden die Kommentare von Zug 1–5 eingeklappt.",
            ),
            self.chk_collapse_ancestors,
        ))

        self.chk_collapse_session_dup = QCheckBox(enable_label)
        self.chk_collapse_session_dup.setMinimumWidth(ctrl_width)
        self.chk_collapse_session_dup.setChecked(bool(self.get_setting("comment_collapse_session_duplicates_enabled", False)))
        self.chk_collapse_session_dup.toggled.connect(
            lambda c: self.set_setting("comment_collapse_session_duplicates_enabled", bool(c))
        )
        v_comments.addWidget(self._make_hairline_row(
            tr_ui("settings.collapse_session_dup_title", "Wiederholungen in derselben Sitzung:"),
            tr_ui(
                "settings.collapse_session_dup_sub",
                "Zeigt jeden Kommentar beim ersten Auftreten in deiner laufenden Trainingssitzung komplett. Kommt dieselbe Stellung in einer anderen Variante erneut vor, wird er für den Rest der Sitzung eingeklappt.",
            ),
            self.chk_collapse_session_dup,
            is_last=True,
        ))

        layout.addWidget(g_comments)
        layout.addStretch()

    def _toggle_collapse_example_preview(self):
        self._collapse_example_expanded = not getattr(self, "_collapse_example_expanded", False)
        self._update_collapse_example_preview()

    def _update_collapse_example_preview(self):
        lbl = getattr(self, "lbl_collapse_example_preview", None)
        if lbl is None:
            return
        from opening_fenix.gui.styles import COLORS

        link_style = f"color: {COLORS['burnt_orange']}; font-weight: bold; text-decoration: none;"
        if getattr(self, "_collapse_example_expanded", False):
            full_text = tr_ui(
                "settings.collapse_example_full",
                "Die Caro-Kann-Verteidigung gehört zu den solidesten Antworten auf 1. e4. Schwarz bereitet den Vorstoß d5 vor und hält im Gegensatz zur Französischen Verteidigung den Läufer auf c8 offen. Das einzige Problem ist der etwas geringere Raum – genau das nutzen wir in diesem Kapitel aus.",
            )
            lbl.setText(
                f"<b>1.</b> <span style='color:{COLORS['brown_text']}; font-weight:bold;'>e4 c6</span>"
                f"<div style='font-style: italic; color: {COLORS['light_text']}; margin-left: 14px; margin-top: 2px;'>"
                f"{full_text} <a href='toggle' style='{link_style}'>▴</a></div>"
            )
        else:
            collapsed_text = tr_ui(
                "settings.collapse_example_collapsed",
                "Die Caro-Kann-Verteidigung gehört zu den solidesten Antworten auf 1. e4",
            )
            lbl.setText(
                f"<b>1.</b> <span style='color:{COLORS['brown_text']}; font-weight:bold;'>e4 c6</span>"
                f"<div style='font-style: italic; color: {COLORS['light_text']}; margin-left: 14px; margin-top: 2px;'>"
                f"📖 {collapsed_text} <a href='toggle' style='{link_style}'>...</a></div>"
            )

    def _on_collapse_before_var_toggled(self, checked: bool):
        self.set_setting("comment_collapse_before_variation_enabled", bool(checked))
        if hasattr(self, "spin_collapse_min_len") and self.spin_collapse_min_len is not None:
            self.spin_collapse_min_len.setEnabled(bool(checked))

    def _on_leadup_mode_changed(self):
        self.set_setting("leadup_skip_mode", self.combo_leadup_mode.currentData())
        self._update_leadup_controls_state()

    def _update_leadup_controls_state(self):
        mode = self.combo_leadup_mode.currentData()
        self.spin_leadup_box.setEnabled(mode == "leitner_box")
        self.spin_leadup_session_limit.setEnabled(mode == "session_count")
        self.chk_leadup_once_per_session.setEnabled(mode != "off")

    def _update_box_unit_labels(self, box_num: int):
        """Updates box interval unit combo texts to singular (value == 1) or plural."""
        spin = self.box_spinboxes.get(box_num)
        combo = self.box_unit_combos.get(box_num)
        if not spin or not combo:
            return
        is_singular = (spin.value() == 1)
        if is_singular:
            labels = {
                "minutes": tr_ui("common.unit_minute", "Minute"),
                "hours": tr_ui("common.unit_hour", "Stunde"),
                "days": tr_ui("common.unit_day", "Tag"),
                "months": tr_ui("common.unit_month", "Monat"),
            }
        else:
            labels = {
                "minutes": tr_ui("common.unit_minutes", "Minuten"),
                "hours": tr_ui("common.unit_hours", "Stunden"),
                "days": tr_ui("common.unit_days", "Tage"),
                "months": tr_ui("common.unit_months", "Monate"),
            }
        for i in range(combo.count()):
            unit_key = combo.itemData(i)
            if unit_key in labels:
                combo.setItemText(i, labels[unit_key])

    def on_interval_preset_changed(self):
        from opening_fenix.core.services.training_service import DEFAULT_BOX_INTERVALS
        preset = self.combo_interval_preset.currentData()
        self.set_setting("interval_preset", preset)
        if preset in DEFAULT_BOX_INTERVALS:
            def_dict = DEFAULT_BOX_INTERVALS[preset]
            for box_num in range(1, 8):
                if box_num in def_dict:
                    val, unit = def_dict[box_num]
                    spin = self.box_spinboxes.get(box_num)
                    combo = self.box_unit_combos.get(box_num)
                    if spin and combo:
                        spin.blockSignals(True); combo.blockSignals(True)
                        spin.setValue(val)
                        u_idx = combo.findData(unit)
                        if u_idx >= 0: combo.setCurrentIndex(u_idx)
                        spin.blockSignals(False); combo.blockSignals(False)
                        self._update_box_unit_labels(box_num)
        self.update_interval_inputs_state()

    def update_interval_inputs_state(self):
        is_custom = (self.combo_interval_preset.currentData() == "custom")
        for spin in self.box_spinboxes.values(): spin.setEnabled(is_custom)
        for combo in self.box_unit_combos.values(): combo.setEnabled(is_custom)

    def on_custom_intervals_changed(self):
        if self.combo_interval_preset.currentData() != "custom": return
        custom_data = {}
        for box_num in range(1, 8):
            spin = self.box_spinboxes.get(box_num)
            combo = self.box_unit_combos.get(box_num)
            if spin and combo:
                custom_data[str(box_num)] = {"value": spin.value(), "unit": combo.currentData()}
        self.set_setting("custom_intervals", custom_data)

