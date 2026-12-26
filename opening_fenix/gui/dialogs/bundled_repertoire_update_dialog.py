from typing import Dict, List, Optional, Tuple

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from opening_fenix.core.services.bundled_repertoire_update_service import (
    ACTION_KEEP,
    ACTION_MERGE,
    ACTION_REPLACE,
    MergeOptions,
    RepertoireDiffSummary,
    apply_bundled_repertoire_updates,
)
from opening_fenix.core.translation import tr_ui
from opening_fenix.gui.scaling import scale
from opening_fenix.gui.styles import COLORS, get_bw_glass_style, set_consistent_icon


def format_diff_lines(diff: RepertoireDiffSummary) -> List[str]:
    """Formats a RepertoireDiffSummary into localized, human-readable bullet items."""
    parts: List[str] = []

    if diff.moves_added:
        parts.append(
            tr_ui(
                "bundle_update.diff_moves_added",
                "+{count} neue Züge",
                count=diff.moves_added,
            )
        )
    if diff.moves_removed:
        parts.append(
            tr_ui(
                "bundle_update.diff_moves_removed",
                "-{count} Züge (nur in deiner Version)",
                count=diff.moves_removed,
            )
        )
    if diff.move_level_changes:
        parts.append(
            tr_ui(
                "bundle_update.diff_level_changes",
                "{count} Level-Änderungen",
                count=diff.move_level_changes,
            )
        )
    if diff.levels_added:
        parts.append(
            tr_ui(
                "bundle_update.diff_levels_added",
                "Neue Level: {names}",
                names=", ".join(diff.levels_added),
            )
        )
    if diff.levels_removed:
        parts.append(
            tr_ui(
                "bundle_update.diff_levels_removed",
                "Entfernte Level: {names}",
                names=", ".join(diff.levels_removed),
            )
        )
    if diff.levels_renamed:
        renamed_txt = ", ".join(f"{old} → {new}" for old, new in diff.levels_renamed)
        parts.append(
            tr_ui(
                "bundle_update.diff_levels_renamed",
                "Umbenannte Level: {names}",
                names=renamed_txt,
            )
        )
    if diff.comments_added:
        parts.append(
            tr_ui(
                "bundle_update.diff_comments_added",
                "+{count} neue Kommentare",
                count=diff.comments_added,
            )
        )
    if diff.comments_edited:
        parts.append(
            tr_ui(
                "bundle_update.diff_comments_edited",
                "{count} geänderte Kommentare",
                count=diff.comments_edited,
            )
        )
    annot_count = diff.variations_changed + diff.nags_changed
    if annot_count:
        parts.append(
            tr_ui(
                "bundle_update.diff_annotations_changed",
                "{count} Varianten-/Bewertungs-Änderungen",
                count=annot_count,
            )
        )
    if diff.extra_files_added:
        parts.append(
            tr_ui(
                "bundle_update.diff_files_added",
                "+{count} neue Zusatzdateien",
                count=diff.extra_files_added,
            )
        )
    if diff.extra_files_modified:
        parts.append(
            tr_ui(
                "bundle_update.diff_files_modified",
                "{count} geänderte Zusatzdateien",
                count=diff.extra_files_modified,
            )
        )
    return parts


class BundledRepertoireUpdateDialog(QDialog):
    """
    First-launch dialog shown after an update when newly bundled repertoires differ
    from the user's existing local repertoires. Lets the user Keep, Merge, or Replace
    each course with automatic safety backups.
    """

    def __init__(
        self,
        diffs: List[RepertoireDiffSummary],
        parent=None,
        user_dir: Optional[str] = None,
    ):
        super().__init__(parent)
        self.diffs = list(diffs)
        self._user_dir = user_dir
        self._action_combos: Dict[str, QComboBox] = {}
        self.apply_results: Optional[dict] = None

        self.setWindowTitle(
            tr_ui("bundle_update.window_title", "Opening Fenix – Kurs-Updates verfügbar")
        )
        self.setMinimumSize(scale(860), scale(580))
        self.resize(scale(940), scale(660))
        self.setStyleSheet(get_bw_glass_style())
        set_consistent_icon(self)

        self._init_ui()
        self._update_merge_panel_visibility()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(scale(24), scale(22), scale(24), scale(22))
        root.setSpacing(scale(14))

        # Header
        lbl_title = QLabel(
            tr_ui("bundle_update.header_title", "📦 Aktualisierte Kurse verfügbar")
        )
        lbl_title.setStyleSheet(
            f"color: {COLORS['burnt_orange']}; font-size: {scale(20)}px; font-weight: 900;"
        )
        lbl_title.setWordWrap(True)
        root.addWidget(lbl_title)

        lbl_sub = QLabel(
            tr_ui(
                "bundle_update.header_subtitle",
                "Diese Installation enthält aktualisierte Versionen deiner Kurse. "
                "Standardmäßig bleibt deine aktuelle Version unverändert – wähle pro Kurs aus, "
                "ob du sie behalten, zusammenführen oder ersetzen möchtest.",
            )
        )
        lbl_sub.setStyleSheet(f"color: {COLORS['brown_text']}; font-size: {scale(13)}px;")
        lbl_sub.setWordWrap(True)
        root.addWidget(lbl_sub)

        # Safety / Training progress info banner
        info_banner = QFrame()
        info_banner.setObjectName("BundleInfoBanner")
        info_banner.setStyleSheet(
            f"""
            #BundleInfoBanner {{
                background-color: #f4f8f2;
                border: 1px solid #c5dec0;
                border-radius: {scale(8)}px;
            }}
            """
        )
        info_lay = QVBoxLayout(info_banner)
        info_lay.setContentsMargins(scale(12), scale(8), scale(12), scale(8))
        lbl_info = QLabel(
            tr_ui(
                "bundle_update.safety_note",
                "🛡️ Sicherheit: Vor jedem Ersetzen oder Zusammenführen wird automatisch ein Backup erstellt. "
                "Dein Trainingsfortschritt (Leitner-Boxen & Serien) bleibt für alle beibehaltenen Züge erhalten.",
            )
        )
        lbl_info.setStyleSheet(f"color: #2f5b29; font-size: {scale(12)}px;")
        lbl_info.setWordWrap(True)
        info_lay.addWidget(lbl_info)
        root.addWidget(info_banner)

        # Quick bulk action row
        bulk_row = QHBoxLayout()
        bulk_row.setSpacing(scale(8))
        lbl_bulk = QLabel(tr_ui("bundle_update.bulk_label", "Für alle Kurse:"))
        lbl_bulk.setStyleSheet(
            f"color: {COLORS['brown_text']}; font-size: {scale(12)}px; font-weight: bold;"
        )
        bulk_row.addWidget(lbl_bulk)

        btn_keep_all = QPushButton(tr_ui("bundle_update.bulk_keep_all", "Alle behalten"))
        btn_keep_all.setProperty("class", "SmallBtn")
        btn_keep_all.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_keep_all.clicked.connect(lambda: self._set_all_actions(ACTION_KEEP))
        bulk_row.addWidget(btn_keep_all)

        btn_merge_all = QPushButton(tr_ui("bundle_update.bulk_merge_all", "Alle zusammenführen"))
        btn_merge_all.setProperty("class", "SmallBtn")
        btn_merge_all.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_merge_all.clicked.connect(lambda: self._set_all_actions(ACTION_MERGE))
        bulk_row.addWidget(btn_merge_all)

        btn_replace_all = QPushButton(tr_ui("bundle_update.bulk_replace_all", "Alle ersetzen"))
        btn_replace_all.setProperty("class", "SmallBtn")
        btn_replace_all.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_replace_all.clicked.connect(lambda: self._set_all_actions(ACTION_REPLACE))
        bulk_row.addWidget(btn_replace_all)

        bulk_row.addStretch(1)
        root.addLayout(bulk_row)

        # Scrollable list of changed courses
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setObjectName("BundleDiffScroll")
        scroll.setStyleSheet(
            f"""
            #BundleDiffScroll {{
                border: 1px solid rgba(0, 0, 0, 0.12);
                border-radius: {scale(10)}px;
                background-color: #faf8f5;
            }}
            """
        )

        list_container = QWidget()
        list_container.setObjectName("BundleDiffContainer")
        list_container.setStyleSheet("#BundleDiffContainer { background-color: #faf8f5; }")
        list_layout = QVBoxLayout(list_container)
        list_layout.setContentsMargins(scale(12), scale(12), scale(12), scale(12))
        list_layout.setSpacing(scale(10))

        for diff in self.diffs:
            card = self._build_course_card(diff)
            list_layout.addWidget(card)

        list_layout.addStretch(1)
        scroll.setWidget(list_container)
        root.addWidget(scroll, 1)

        # Merge Options Panel (visible only when >= 1 course is set to Merge)
        self.merge_panel = QFrame()
        self.merge_panel.setObjectName("BundleMergeOptionsPanel")
        self.merge_panel.setStyleSheet(
            f"""
            #BundleMergeOptionsPanel {{
                background-color: #fffaf3;
                border: 1px solid #e5cfa8;
                border-radius: {scale(10)}px;
            }}
            """
        )
        m_lay = QVBoxLayout(self.merge_panel)
        m_lay.setContentsMargins(scale(14), scale(10), scale(14), scale(12))
        m_lay.setSpacing(scale(8))

        m_hdr_row = QHBoxLayout()
        lbl_m_hdr = QLabel(
            tr_ui("bundle_update.merge_options_title", "⚙️ Optionen für Zusammenführen (Merge)")
        )
        lbl_m_hdr.setStyleSheet(
            f"color: {COLORS['burnt_orange']}; font-size: {scale(13)}px; font-weight: bold;"
        )
        m_hdr_row.addWidget(lbl_m_hdr)
        m_hdr_row.addStretch(1)

        btn_preset_protect = QPushButton(
            tr_ui("bundle_update.preset_protect_mine", "Eigene Änderungen schützen")
        )
        btn_preset_protect.setProperty("class", "SmallBtn")
        btn_preset_protect.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_preset_protect.setToolTip(
            tr_ui(
                "bundle_update.preset_protect_mine_tip",
                "Fügt neue Züge & fehlende Kommentare hinzu, behält aber deine bestehenden Kommentare, Level und Varianten.",
            )
        )
        btn_preset_protect.clicked.connect(self._apply_preset_protect_mine)
        m_hdr_row.addWidget(btn_preset_protect)

        btn_preset_take = QPushButton(
            tr_ui("bundle_update.preset_take_updates", "Kurs-Updates übernehmen")
        )
        btn_preset_take.setProperty("class", "SmallBtn")
        btn_preset_take.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_preset_take.setToolTip(
            tr_ui(
                "bundle_update.preset_take_updates_tip",
                "Übernimmt neue Kommentare, Level und Varianten aus dem Update, behält aber deine eigenen zusätzlichen Züge.",
            )
        )
        btn_preset_take.clicked.connect(self._apply_preset_take_updates)
        m_hdr_row.addWidget(btn_preset_take)
        m_lay.addLayout(m_hdr_row)

        grid = QGridLayout()
        grid.setHorizontalSpacing(scale(14))
        grid.setVerticalSpacing(scale(6))

        # 1. Conflicting comments
        grid.addWidget(
            QLabel(tr_ui("bundle_update.opt_comments", "Abweichende Kommentare:")), 0, 0
        )
        self.combo_comments = QComboBox()
        self.combo_comments.addItem(
            tr_ui("bundle_update.opt_comments_keep", "Meine behalten (leere füllen)"),
            "keep_mine",
        )
        self.combo_comments.addItem(
            tr_ui("bundle_update.opt_comments_new", "Neue Kurs-Kommentare verwenden"),
            "use_new",
        )
        self.combo_comments.addItem(
            tr_ui("bundle_update.opt_comments_combine", "Beide kombinieren"),
            "combine",
        )
        grid.addWidget(self.combo_comments, 0, 1)

        # 2. Level changes
        grid.addWidget(
            QLabel(tr_ui("bundle_update.opt_levels", "Level-Änderungen:")), 0, 2
        )
        self.combo_levels = QComboBox()
        self.combo_levels.addItem(
            tr_ui("bundle_update.opt_levels_keep", "Meine Level behalten"),
            "keep_mine",
        )
        self.combo_levels.addItem(
            tr_ui("bundle_update.opt_levels_new", "Neue Kurs-Level übernehmen"),
            "use_new",
        )
        grid.addWidget(self.combo_levels, 0, 3)

        # 3. Variation labels & NAGs
        grid.addWidget(
            QLabel(tr_ui("bundle_update.opt_annotations", "Varianten & Bewertungen:")), 1, 0
        )
        self.combo_annotations = QComboBox()
        self.combo_annotations.addItem(
            tr_ui("bundle_update.opt_annotations_keep", "Meine behalten (leere füllen)"),
            "keep_mine",
        )
        self.combo_annotations.addItem(
            tr_ui("bundle_update.opt_annotations_new", "Neue aus Update übernehmen"),
            "use_new",
        )
        grid.addWidget(self.combo_annotations, 1, 1)

        # 4. Extra course files
        grid.addWidget(
            QLabel(tr_ui("bundle_update.opt_extra_files", "Zusatzdateien (PGNs/Cover):")), 1, 2
        )
        self.combo_extra_files = QComboBox()
        self.combo_extra_files.addItem(
            tr_ui("bundle_update.opt_extra_files_missing", "Nur fehlende hinzufügen"),
            "add_missing",
        )
        self.combo_extra_files.addItem(
            tr_ui("bundle_update.opt_extra_files_overwrite", "Mit neuen überschreiben"),
            "overwrite",
        )
        grid.addWidget(self.combo_extra_files, 1, 3)

        for opt_combo in (
            self.combo_comments,
            self.combo_levels,
            self.combo_annotations,
            self.combo_extra_files,
        ):
            opt_combo.setMinimumWidth(scale(220))
            opt_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)

        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        m_lay.addLayout(grid)
        root.addWidget(self.merge_panel)

        # Footer buttons
        footer = QHBoxLayout()
        footer.setSpacing(scale(10))

        btn_later = QPushButton(tr_ui("bundle_update.btn_later", "Später entscheiden"))
        btn_later.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_later.clicked.connect(self.reject)
        footer.addWidget(btn_later)

        footer.addStretch(1)

        self.btn_apply = QPushButton(tr_ui("bundle_update.btn_apply", "Auswahl anwenden"))
        self.btn_apply.setDefault(True)
        self.btn_apply.setStyleSheet(
            f"""
            QPushButton {{
                background-color: {COLORS['burnt_orange']};
                color: white;
                font-weight: bold;
                font-size: {scale(13)}px;
                padding: {scale(8)}px {scale(20)}px;
                border-radius: {scale(8)}px;
                border: none;
            }}
            QPushButton:hover {{
                background-color: #b84b1a;
            }}
            """
        )
        self.btn_apply.clicked.connect(self._on_apply_clicked)
        footer.addWidget(self.btn_apply)

        root.addLayout(footer)

    def _build_course_card(self, diff: RepertoireDiffSummary) -> QFrame:
        card = QFrame()
        card.setObjectName("BundleCourseCard")
        card.setStyleSheet(
            f"""
            #BundleCourseCard {{
                background-color: #ffffff;
                border: 1px solid rgba(0, 0, 0, 0.12);
                border-radius: {scale(8)}px;
            }}
            """
        )
        lay = QVBoxLayout(card)
        lay.setContentsMargins(scale(12), scale(10), scale(12), scale(10))
        lay.setSpacing(scale(6))

        top_row = QHBoxLayout()
        lbl_name = QLabel(diff.repo_name)
        lbl_name.setStyleSheet(
            f"color: {COLORS['brown_text']}; font-size: {scale(14)}px; font-weight: bold;"
        )
        lbl_name.setWordWrap(True)
        top_row.addWidget(lbl_name, 1)

        combo = QComboBox()
        combo.addItem(
            tr_ui("bundle_update.action_keep", "Aktuelle Version behalten"),
            ACTION_KEEP,
        )
        combo.addItem(
            tr_ui("bundle_update.action_merge", "Mit neuer Version zusammenführen"),
            ACTION_MERGE,
        )
        combo.addItem(
            tr_ui("bundle_update.action_replace", "Durch neue Version ersetzen"),
            ACTION_REPLACE,
        )
        combo.setCurrentIndex(0)  # Safe default: Keep current
        combo.setMinimumWidth(scale(275))
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        combo.currentIndexChanged.connect(self._update_merge_panel_visibility)
        self._action_combos[diff.repo_name] = combo
        top_row.addWidget(combo)
        lay.addLayout(top_row)

        diff_lines = format_diff_lines(diff)
        summary_text = "  •  ".join(diff_lines)
        lbl_diff = QLabel(summary_text)
        lbl_diff.setStyleSheet(f"color: #555555; font-size: {scale(12)}px;")
        lbl_diff.setWordWrap(True)
        lay.addWidget(lbl_diff)

        return card

    def _set_all_actions(self, action: str):
        for combo in self._action_combos.values():
            idx = combo.findData(action)
            if idx >= 0:
                combo.setCurrentIndex(idx)
        self._update_merge_panel_visibility()

    def _update_merge_panel_visibility(self):
        any_merge = any(
            combo.currentData() == ACTION_MERGE for combo in self._action_combos.values()
        )
        self.merge_panel.setVisible(any_merge)

    def _apply_preset_protect_mine(self):
        self._select_combo_data(self.combo_comments, "keep_mine")
        self._select_combo_data(self.combo_levels, "keep_mine")
        self._select_combo_data(self.combo_annotations, "keep_mine")
        self._select_combo_data(self.combo_extra_files, "add_missing")

    def _apply_preset_take_updates(self):
        self._select_combo_data(self.combo_comments, "use_new")
        self._select_combo_data(self.combo_levels, "use_new")
        self._select_combo_data(self.combo_annotations, "use_new")
        self._select_combo_data(self.combo_extra_files, "overwrite")

    @staticmethod
    def _select_combo_data(combo: QComboBox, value: str):
        idx = combo.findData(value)
        if idx >= 0:
            combo.setCurrentIndex(idx)

    def get_selected_decisions(self) -> List[Tuple[RepertoireDiffSummary, str]]:
        return [
            (diff, self._action_combos[diff.repo_name].currentData() or ACTION_KEEP)
            for diff in self.diffs
        ]

    def get_merge_options(self) -> MergeOptions:
        return MergeOptions(
            comment_policy=self.combo_comments.currentData() or "keep_mine",
            level_policy=self.combo_levels.currentData() or "keep_mine",
            annotation_policy=self.combo_annotations.currentData() or "keep_mine",
            extra_files_policy=self.combo_extra_files.currentData() or "add_missing",
        )

    def _on_apply_clicked(self):
        self.btn_apply.setEnabled(False)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            decisions = self.get_selected_decisions()
            merge_opts = self.get_merge_options()
            self.apply_results = apply_bundled_repertoire_updates(
                decisions=decisions,
                merge_options=merge_opts,
                user_dir=self._user_dir,
                create_backup=True,
            )
        finally:
            QApplication.restoreOverrideCursor()
            self.btn_apply.setEnabled(True)

        errors = (self.apply_results or {}).get("errors") or {}
        if errors:
            err_lines = "\n".join(f"• {name}: {msg}" for name, msg in errors.items())
            QMessageBox.warning(
                self,
                tr_ui("bundle_update.error_title", "Fehler beim Aktualisieren"),
                tr_ui(
                    "bundle_update.error_body",
                    "Einige Kurse konnten nicht aktualisiert werden:\n{errors}",
                    errors=err_lines,
                ),
            )
        self.accept()
