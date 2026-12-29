"""
Interactive preview & edit dialog for translating repertoire variation names (DE <-> EN).

Uses the 4-tier chess-aware pipeline in
`opening_fenix.core.services.variation_translation_service`.
Already-translated entries are kept untouched and shown in a separate read-only
section at the bottom of the table.
"""

from typing import List, Optional

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from opening_fenix.core.services.variation_translation_service import (
    apply_repertoire_variation_translations,
    detect_repertoire_variation_languages,
    preview_repertoire_variation_translations,
)
from opening_fenix.core.translation import tr_ui, tr_widget
from opening_fenix.gui.styles import (
    COLORS,
    apply_dark_mode_to_widget,
    get_bw_glass_style,
    is_dark_mode,
    scale,
    set_consistent_icon,
)

_LANGUAGES = ["DE", "EN"]

_COL_APPLY = 0
_COL_SLOT = 1
_COL_SOURCE = 2
_COL_TARGET = 3


class VariationTranslationWorker(QThread):
    """Runs variation translation preview asynchronously so the UI stays responsive."""

    progress_signal = pyqtSignal(int, int)
    finished_signal = pyqtSignal(bool, str, list)

    def __init__(
        self,
        repo_name: str,
        src_lang: str,
        tgt_lang: str,
        allow_web: bool = True,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.repo_name = repo_name
        self.src_lang = src_lang
        self.tgt_lang = tgt_lang
        self.allow_web = allow_web

    def run(self):
        ok, err, rows = preview_repertoire_variation_translations(
            self.repo_name,
            src_lang=self.src_lang,
            tgt_lang=self.tgt_lang,
            overwrite=False,
            allow_web=self.allow_web,
            progress_callback=lambda cur, tot: self.progress_signal.emit(cur, tot),
        )
        self.finished_signal.emit(ok, err, rows)


class VariationTranslationDialog(QDialog):
    """
    Clean DE <-> EN dialog to preview, inline-edit, and apply chess-aware
    variation name translations for a repertoire.
    """

    def __init__(
        self,
        repo_name: str,
        parent: Optional[QWidget] = None,
        main_window=None,
        initial_src_lang: Optional[str] = None,
        initial_tgt_lang: Optional[str] = None,
        auto_load: bool = True,
    ):
        super().__init__(parent)
        self.repo_name = repo_name
        self.main_window = main_window
        self._rows: List[dict] = []
        self._populating = False
        self._worker: Optional[VariationTranslationWorker] = None
        self._dark = is_dark_mode()

        # Auto-detect the dominant variation language (DE or EN) if not explicitly passed
        src_lang = (initial_src_lang or "").upper().strip()
        tgt_lang = (initial_tgt_lang or "").upper().strip()
        if not src_lang and auto_load:
            detected = detect_repertoire_variation_languages(repo_name)
            de_cnt = detected.get("de", 0)
            en_cnt = detected.get("en", 0)
            if en_cnt > de_cnt:
                src_lang = "EN"
            else:
                src_lang = "DE"
        if src_lang not in _LANGUAGES:
            src_lang = "DE"
        if tgt_lang not in _LANGUAGES or tgt_lang == src_lang:
            tgt_lang = "EN" if src_lang == "DE" else "DE"

        self.setWindowTitle(
            tr_ui("var_translate.dlg_title", "Variantennamen übersetzen — {repo}", repo=repo_name)
        )
        self.setMinimumSize(scale(640), scale(500))
        self.resize(scale(780), scale(620))

        self.setStyleSheet(get_bw_glass_style())
        set_consistent_icon(self)

        self._build_ui(src_lang, tgt_lang)

        if self._dark:
            apply_dark_mode_to_widget(self, True)

        if auto_load:
            self.start_preview()

    def _compact_btn_style(self) -> str:
        if self._dark:
            return f"""
                QPushButton {{
                    background-color: #252b36;
                    color: #e2e8f0;
                    border: 1px solid #3b4454;
                    border-radius: {scale(5)}px;
                    padding: {scale(2)}px {scale(10)}px;
                    min-height: 0px;
                    min-width: 0px;
                    font-size: {scale(12)}px;
                    font-weight: 600;
                }}
                QPushButton:hover {{
                    background-color: #313949;
                    border-color: #d35400;
                }}
            """
        return f"""
            QPushButton {{
                background-color: #f8fafc;
                color: #1e293b;
                border: 1px solid #cbd5e1;
                border-radius: {scale(5)}px;
                padding: {scale(2)}px {scale(10)}px;
                min-height: 0px;
                min-width: 0px;
                font-size: {scale(12)}px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: #eef2f6;
                border-color: #d35400;
            }}
        """

    def _build_ui(self, initial_src_lang: str, initial_tgt_lang: str):
        root = QVBoxLayout(self)
        root.setContentsMargins(scale(20), scale(18), scale(20), scale(18))
        root.setSpacing(scale(12))

        # Header description
        lbl_desc = QLabel(
            tr_ui(
                "var_translate.dlg_subtitle",
                "Übersetzt Variantennamen (V1–V3) schachbewusst über Zugerkennung, ECO-Position und Schachglossar. "
                "Prüfe und bearbeite jeden Vorschlag vor dem Übernehmen.",
            )
        )
        lbl_desc.setWordWrap(True)
        sub_color = "#a1a8b5" if self._dark else COLORS.get("bw_sub_text", "#5c5550")
        lbl_desc.setStyleSheet(f"color: {sub_color}; font-size: {scale(12)}px;")
        root.addWidget(lbl_desc)

        # Top control bar (DE <-> EN only)
        controls = QHBoxLayout()
        controls.setSpacing(scale(8))

        controls.addWidget(QLabel(tr_ui("var_translate.lbl_source", "Quelle:")))
        self.combo_src = QComboBox()
        self.combo_src.addItems(_LANGUAGES)
        self.combo_src.setCurrentText(initial_src_lang)
        self.combo_src.setMinimumWidth(scale(74))
        self.combo_src.currentIndexChanged.connect(self._on_src_changed)
        controls.addWidget(self.combo_src)

        self.btn_swap = QPushButton("⇄")
        self.btn_swap.setObjectName("VarSwapBtn")
        self.btn_swap.setFixedSize(scale(48), scale(32))
        self.btn_swap.setToolTip(tr_ui("var_translate.tooltip_swap", "Quell- und Zielsprache tauschen"))
        self.btn_swap.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_swap.setStyleSheet(
            f"""
            QPushButton#VarSwapBtn {{
                padding: 0px {scale(8)}px;
                min-width: 0px;
                min-height: 0px;
                font-size: {scale(15)}px;
                font-weight: 700;
                border-radius: {scale(6)}px;
                border: 1px solid {'#3b4454' if self._dark else '#cbd5e1'};
                background-color: {'#252b36' if self._dark else '#ffffff'};
                color: {'#e2e8f0' if self._dark else '#1e293b'};
            }}
            QPushButton#VarSwapBtn:hover {{
                border-color: #d35400;
                background-color: {'#313949' if self._dark else '#fff5eb'};
            }}
            """
        )
        self.btn_swap.clicked.connect(self._swap_languages)
        controls.addWidget(self.btn_swap)
        controls.addSpacing(scale(4))

        controls.addWidget(QLabel(tr_ui("var_translate.lbl_target", "Ziel:")))
        self.combo_tgt = QComboBox()
        self.combo_tgt.addItems(_LANGUAGES)
        self.combo_tgt.setCurrentText(initial_tgt_lang)
        self.combo_tgt.setMinimumWidth(scale(74))
        self.combo_tgt.currentIndexChanged.connect(self._on_tgt_changed)
        controls.addWidget(self.combo_tgt)

        controls.addStretch()

        self.btn_refresh = QPushButton(tr_widget("var_translate.btn_refresh", "🔄 Vorschau aktualisieren"))
        self.btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_refresh.setStyleSheet(self._compact_btn_style())
        self.btn_refresh.setFixedHeight(scale(30))
        self.btn_refresh.clicked.connect(self.start_preview)
        controls.addWidget(self.btn_refresh)

        root.addLayout(controls)

        # Progress bar
        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedHeight(scale(14))
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setVisible(False)
        root.addWidget(self.progress_bar)

        # Main preview table (4 clean columns)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels([
            "✓",
            tr_ui("var_translate.col_slot", "Feld"),
            tr_ui("var_translate.col_source", "Quelle"),
            tr_ui("var_translate.col_target", "Vorschlag (bearbeitbar)"),
        ])
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setWordWrap(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(scale(36))

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(_COL_APPLY, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(_COL_SLOT, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(_COL_SOURCE, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(_COL_TARGET, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(_COL_APPLY, scale(42))
        self.table.setColumnWidth(_COL_SLOT, scale(52))

        self.table.itemChanged.connect(self._on_table_item_changed)
        root.addWidget(self.table, 1)

        # Status summary label
        self.lbl_status = QLabel("")
        self.lbl_status.setStyleSheet(f"color: {sub_color}; font-size: {scale(12)}px;")
        root.addWidget(self.lbl_status)

        # Bottom action bar (Cancel + Apply only)
        bottom = QHBoxLayout()
        bottom.setSpacing(scale(8))
        bottom.addStretch()

        self.btn_cancel = QPushButton(tr_widget("common.cancel", "Abbrechen"))
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.reject)
        bottom.addWidget(self.btn_cancel)

        self.btn_apply = QPushButton(tr_widget("var_translate.btn_apply", "Ausgewählte übernehmen ({count})", count=0))
        self.btn_apply.setProperty("class", "Primary")
        self.btn_apply.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_apply.setStyleSheet(
            f"""
            QPushButton {{
                background-color: #d35400;
                color: #ffffff;
                border: 1px solid #d35400;
                border-radius: {scale(6)}px;
                padding: {scale(7)}px {scale(16)}px;
                font-weight: 700;
                font-size: {scale(13)}px;
            }}
            QPushButton:hover {{
                background-color: #e67e22;
                border-color: #e67e22;
            }}
            QPushButton:disabled {{
                background-color: {'#3a3f4b' if self._dark else '#cbd5e1'};
                border-color: {'#3a3f4b' if self._dark else '#cbd5e1'};
                color: {'#7f8794' if self._dark else '#64748b'};
            }}
            """
        )
        self.btn_apply.setEnabled(False)
        self.btn_apply.clicked.connect(self._apply_selected)
        bottom.addWidget(self.btn_apply)

        root.addLayout(bottom)

    def _on_src_changed(self):
        if self._populating:
            return
        src = self.combo_src.currentText()
        opp = "EN" if src == "DE" else "DE"
        self.combo_tgt.blockSignals(True)
        self.combo_tgt.setCurrentText(opp)
        self.combo_tgt.blockSignals(False)
        self.start_preview()

    def _on_tgt_changed(self):
        if self._populating:
            return
        tgt = self.combo_tgt.currentText()
        opp = "EN" if tgt == "DE" else "DE"
        self.combo_src.blockSignals(True)
        self.combo_src.setCurrentText(opp)
        self.combo_src.blockSignals(False)
        self.start_preview()

    def _swap_languages(self):
        s = self.combo_src.currentText()
        t = self.combo_tgt.currentText()
        self.combo_src.blockSignals(True)
        self.combo_tgt.blockSignals(True)
        self.combo_src.setCurrentText(t)
        self.combo_tgt.setCurrentText(s)
        self.combo_src.blockSignals(False)
        self.combo_tgt.blockSignals(False)
        self.start_preview()

    def start_preview(self):
        src = self.combo_src.currentText().lower().strip()
        tgt = self.combo_tgt.currentText().lower().strip()
        if src == tgt:
            return

        if self._worker and self._worker.isRunning():
            return

        self.btn_refresh.setEnabled(False)
        self.btn_apply.setEnabled(False)
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setVisible(True)
        self.lbl_status.setText(tr_ui("var_translate.status_loading", "Analysiere Variantennamen..."))

        self._worker = VariationTranslationWorker(
            self.repo_name,
            src_lang=src,
            tgt_lang=tgt,
            allow_web=True,
            parent=self,
        )
        self._worker.progress_signal.connect(self._on_worker_progress)
        self._worker.finished_signal.connect(self._on_worker_finished)
        self._worker.start()

    def _on_worker_progress(self, current: int, total: int):
        if total > 0:
            self.progress_bar.setRange(0, total)
            self.progress_bar.setValue(current)
            self.progress_bar.setFormat(f"{current} / {total}")

    def _on_worker_finished(self, ok: bool, err: str, rows: list):
        self.progress_bar.setVisible(False)
        self.btn_refresh.setEnabled(True)

        if not ok:
            self.lbl_status.setText(err)
            QMessageBox.warning(
                self,
                tr_ui("var_translate.dlg_title_short", "Variantennamen übersetzen"),
                err or tr_ui("var_translate.err_preview_failed", "Vorschau konnte nicht erstellt werden."),
            )
            return

        self.set_preview_rows(rows)

    def set_preview_rows(self, rows: List[dict]):
        """Sets preview rows directly (used by worker and unit tests)."""
        self._rows = [dict(r) for r in rows]
        for r in self._rows:
            has_existing = bool((r.get("existing_target") or "").strip())
            if has_existing:
                r["should_apply"] = False
            elif "should_apply" not in r:
                r["should_apply"] = True
        self._render_table()

    def _render_table(self):
        pending_indices = [
            i for i, r in enumerate(self._rows) if not (r.get("existing_target") or "").strip()
        ]
        done_indices = [
            i for i, r in enumerate(self._rows) if (r.get("existing_target") or "").strip()
        ]

        total_table_rows = len(pending_indices) + (1 + len(done_indices) if done_indices else 0)

        self._populating = True
        self.table.clearSpans()
        self.table.setRowCount(total_table_rows)

        t_row = 0
        # 1. Pending (new) translations at the top
        for data_idx in pending_indices:
            r = self._rows[data_idx]

            chk_item = QTableWidgetItem()
            chk_item.setFlags(
                Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
            )
            chk_item.setCheckState(Qt.CheckState.Checked if r.get("should_apply") else Qt.CheckState.Unchecked)
            chk_item.setData(Qt.ItemDataRole.UserRole, data_idx)
            chk_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(t_row, _COL_APPLY, chk_item)

            slot_item = QTableWidgetItem(f"V{r.get('slot', 1)}")
            slot_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            slot_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(t_row, _COL_SLOT, slot_item)

            src_item = QTableWidgetItem(r.get("src_text", ""))
            src_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            src_item.setToolTip(r.get("src_text", ""))
            self.table.setItem(t_row, _COL_SOURCE, src_item)

            tgt_item = QTableWidgetItem(r.get("proposed_target", ""))
            tgt_item.setFlags(
                Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEditable
            )
            tgt_item.setData(Qt.ItemDataRole.UserRole, data_idx)
            self.table.setItem(t_row, _COL_TARGET, tgt_item)

            t_row += 1

        # 2. Already-translated section at the bottom (untouched, read-only)
        if done_indices:
            sec_bg = QBrush(QColor("#2c323d" if self._dark else "#f1f5f9"))
            sec_fg = QBrush(QColor("#94a3b8" if self._dark else "#475569"))
            sec_item = QTableWidgetItem(
                tr_ui(
                    "var_translate.section_already_translated",
                    "✓ Bereits übersetzt ({count})",
                    count=len(done_indices),
                )
            )
            sec_item.setFlags(Qt.ItemFlag.NoItemFlags)
            sec_item.setBackground(sec_bg)
            sec_item.setForeground(sec_fg)
            sec_font = QFont(sec_item.font())
            sec_font.setBold(True)
            sec_item.setFont(sec_font)
            self.table.setItem(t_row, 0, sec_item)
            self.table.setSpan(t_row, 0, 1, 4)
            t_row += 1

            muted_fg = QBrush(QColor("#7c8594" if self._dark else "#64748b"))
            for data_idx in done_indices:
                r = self._rows[data_idx]

                chk_item = QTableWidgetItem()
                chk_item.setFlags(Qt.ItemFlag.NoItemFlags)
                chk_item.setCheckState(Qt.CheckState.Unchecked)
                chk_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(t_row, _COL_APPLY, chk_item)

                slot_item = QTableWidgetItem(f"V{r.get('slot', 1)}")
                slot_item.setFlags(Qt.ItemFlag.NoItemFlags)
                slot_item.setForeground(muted_fg)
                slot_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(t_row, _COL_SLOT, slot_item)

                src_item = QTableWidgetItem(r.get("src_text", ""))
                src_item.setFlags(Qt.ItemFlag.NoItemFlags)
                src_item.setForeground(muted_fg)
                self.table.setItem(t_row, _COL_SOURCE, src_item)

                existing = (r.get("existing_target") or "").strip()
                tgt_item = QTableWidgetItem(existing)
                tgt_item.setFlags(Qt.ItemFlag.NoItemFlags)
                tgt_item.setForeground(muted_fg)
                self.table.setItem(t_row, _COL_TARGET, tgt_item)

                t_row += 1

        self._populating = False
        self._update_status_and_counts()

    def _on_table_item_changed(self, item: QTableWidgetItem):
        if self._populating or item is None:
            return
        col = item.column()
        data_idx = item.data(Qt.ItemDataRole.UserRole)
        if data_idx is None or not (0 <= data_idx < len(self._rows)):
            return

        r = self._rows[data_idx]
        # Never allow modifying already-translated rows
        if (r.get("existing_target") or "").strip():
            return

        if col == _COL_APPLY:
            r["should_apply"] = (item.checkState() == Qt.CheckState.Checked)
            self._update_status_and_counts()
        elif col == _COL_TARGET:
            new_val = item.text().strip()
            if new_val != r.get("proposed_target", ""):
                r["proposed_target"] = new_val
                r["should_apply"] = bool(new_val)
                self._populating = True
                chk_item = self.table.item(item.row(), _COL_APPLY)
                if chk_item:
                    chk_item.setCheckState(
                        Qt.CheckState.Checked if new_val else Qt.CheckState.Unchecked
                    )
                self._populating = False
                self._update_status_and_counts()

    def _update_status_and_counts(self):
        total = len(self._rows)
        pending = sum(1 for r in self._rows if not (r.get("existing_target") or "").strip())
        done = total - pending
        selected = sum(
            1
            for r in self._rows
            if not (r.get("existing_target") or "").strip()
            and r.get("should_apply")
            and (r.get("proposed_target") or "").strip()
        )

        if total == 0:
            self.lbl_status.setText(
                tr_ui("var_translate.status_empty", "Keine Variantennamen in der gewählten Quellsprache gefunden.")
            )
        else:
            self.lbl_status.setText(
                tr_ui(
                    "var_translate.status_summary_v2",
                    "{pending} neu zu übersetzen · {done} bereits übersetzt",
                    pending=pending,
                    done=done,
                )
            )
        self.btn_apply.setText(
            tr_ui("var_translate.btn_apply", "Ausgewählte übernehmen ({count})", count=selected)
        )
        self.btn_apply.setEnabled(selected > 0)

    def _apply_selected(self):
        tgt = self.combo_tgt.currentText().lower().strip()
        updates = [
            {
                "position_id": r["position_id"],
                "slot": r["slot"],
                "new_text": (r.get("proposed_target") or "").strip(),
            }
            for r in self._rows
            if not (r.get("existing_target") or "").strip()
            and r.get("should_apply")
            and (r.get("proposed_target") or "").strip()
        ]
        if not updates:
            return

        ok, msg, _count = apply_repertoire_variation_translations(self.repo_name, tgt_lang=tgt, updates=updates)
        if ok:
            QMessageBox.information(self, tr_ui("repo_settings.dlg_done", "Fertig"), msg)
            self.accept()
        else:
            QMessageBox.warning(self, tr_ui("var_translate.dlg_title_short", "Variantennamen übersetzen"), msg)
